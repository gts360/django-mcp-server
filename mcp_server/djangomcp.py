import contextvars
import functools
import hashlib
import inspect
import json
import logging
import os
from importlib import import_module
from io import BytesIO
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Type, Callable

from asgiref.sync import sync_to_async, async_to_sync
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import QuerySet
from django.http import HttpResponse, HttpRequest
from django.utils.encoding import force_bytes
from mcp.server import MCPServer
from mcp.server.extension import Extension, MethodBinding
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.request_state import RequestStateSecurity
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.shared.exceptions import MCPError
from mcp_types import (INTERNAL_ERROR, INVALID_PARAMS, CallToolResult, ElicitRequest, ElicitRequestFormParams,
                       InputRequiredResult, PaginatedRequestParams, RequestParams, Resource as MCPResource,
                       TextContent)
from rest_framework.exceptions import APIException
from rest_framework.mixins import CreateModelMixin, UpdateModelMixin, DestroyModelMixin, ListModelMixin
from rest_framework.serializers import Serializer
from rest_framework.test import APIRequestFactory
from starlette.datastructures import Headers
from starlette.types import Scope, Receive, Send

from .skills import (EXTENSION_ID as SKILLS_EXTENSION_ID, SkillError, SkillFileChanged, is_manifest_uri,
                     load_skills, mime_type as skill_mime_type, read_skill_file)

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

django_request_ctx = contextvars.ContextVar("django_request")



def drf_serialize_output(serializer_class: type[Serializer]):
    """
    This annotation will process the tool result thorugh the given DRF serializer

    ```
    @drf_serialize_output(MyDRFSerializer)
    def my_function(args):
        return MyInstance()
    ```


    :param serializer_class:
    :return:
    """

    def annotator(fn):
        fn.__dmcp_drf_serializer = serializer_class
        return fn

    return annotator


def confirm(fn=None, *, when=None):
    """
    Ask the user before this tool runs. On the first call the client shows a form with the tool's name and
    arguments; the tool runs only when the user accepts. Needs a stateless server and a client that supports
    form elicitation (MCP 2026-07-28); other clients get an error and the tool doesn't run.

    ```
    class RefundTools(MCPToolset):
        @confirm
        def refund_order(self, order_id: int): ...

        @confirm(when=lambda args: args["amount"] > 100)
        def refund(self, order_id: int, amount: float): ...
    ```

    This guards against mistakes, it isn't authorization: a client can answer "accept" without asking anyone.
    An accepted call can be replayed for 10 minutes, so the tool must be safe to run twice.
    """
    def mark(method):
        method._dmcp_confirm = when or True
        return method

    return mark(fn) if fn is not None else mark


class _Confirmation:
    """The `@confirm` round trip (SEP-2322 `input_required`, as ror-mcp-server's `confirm:`).

    The SDK seals our request state and binds it to this tool and these exact arguments, so the answer
    can't be reused for other ones. The tool runs only on a retry carrying our state and an `accept`.
    """

    MAX_ARGUMENTS_BYTES = 2048  # the user must see everything that will run: longer arguments are refused
    SCHEMA = {"type": "object", "properties": {}}  # no fields: accept or decline is the answer

    def __init__(self, tool_name, when, arguments, context):
        self.tool_name = tool_name
        self.when = when
        self.arguments = arguments
        self.context = context
        self.state = f"django_mcp.confirm:{tool_name}"

    def check(self):
        """None when the tool may run, otherwise the result to return instead."""
        context = self.context
        if context.request_state == self.state:
            answer = (context.input_responses or {}).get("confirm")
            if getattr(answer, "action", None) == "accept":
                return None
            # A normal result, not an error: a model retries a tool that failed.
            return CallToolResult(content=[TextContent(type="text", text=f"The user declined {self.tool_name}.")])
        if self.when is not True and not self.when(dict(self.arguments)):
            return None

        capabilities = context.client_capabilities
        elicitation = capabilities.elicitation if capabilities is not None else None
        if (context.protocol_version or "") < "2026-07-28" or elicitation is None or elicitation.form is None:
            return self.refuse("needs a client that supports elicitation (MCP 2026-07-28)")
        shown = json.dumps(self.arguments, cls=DjangoJSONEncoder, indent=2, ensure_ascii=False)
        if len(json.dumps(self.arguments, cls=DjangoJSONEncoder).encode()) > self.MAX_ARGUMENTS_BYTES:
            return self.refuse(f"has arguments too long to show for confirmation "
                               f"(over {self.MAX_ARGUMENTS_BYTES} bytes)")
        message = f"Run {self.tool_name} with these arguments?\n```json\n{shown}\n```"
        return InputRequiredResult(
            input_requests={"confirm": ElicitRequest(params=ElicitRequestFormParams(
                message=message, requested_schema=self.SCHEMA))},
            request_state=self.state,
        )

    def refuse(self, reason):
        return CallToolResult(content=[TextContent(type="text", text=f"{self.tool_name} {reason}.")], is_error=True)


class _SyncToolCallWrapper:
    def __init__(self, fn):
        self.fn = fn
        functools.update_wrapper(self, fn)

    def __call__(self, *args, **kwargs):
        try:
            ret = self.fn(*args, **kwargs)
        except:
            # TODO create kind of exception like "ToolError" that is logged only debug
            logger.exception("Error in tool invocation")
            raise
        if isinstance(ret, QuerySet):
            ret = list(ret)
        serializer_class = getattr(self.fn, '__dmcp_drf_serializer', None)
        if serializer_class is not None:
            ret = serializer_class(ret).data
        return ret


async def _call_starlette_handler(django_request: HttpRequest, session_manager: StreamableHTTPSessionManager):
    """
    Adapts a Django request into a Starlette request and calls session_manager.handle_request.

    Returns:
        A Django HttpResponse
    """
    django_request_ctx.set(django_request)
    body = json.dumps(django_request.data, cls=DjangoJSONEncoder).encode("utf-8")

    # Build ASGI scope
    scope: Scope = {
        "type": "http",
        "http_version": "1.1",
        "method": django_request.method,
        "headers": [
                       (key.lower().encode("latin-1"), value.encode("latin-1"))
                       for key, value in django_request.headers.items() if key.lower() != "content-length"
                   ] + [(b"content-length", str(len(body)).encode("latin-1"))],
        "path": django_request.path,
        "raw_path": django_request.get_full_path().encode("utf-8"),
        "query_string": django_request.META["QUERY_STRING"].encode("latin-1"),
        "scheme": "https" if django_request.is_secure() else "http",
        "client": (django_request.META.get("REMOTE_ADDR"), 0),
        "server": (django_request.get_host(), django_request.get_port()),
    }

    async def receive() -> Receive:
        return {
            "type": "http.request",
            "body": body,
            "more_body": False,
        }

    # Prepare to collect send events
    response_started = {}
    response_body = bytearray()

    async def send(message: Send):
        if message["type"] == "http.response.start":
            response_started["status"] = message["status"]
            response_started["headers"] = Headers(raw=message["headers"])
        elif message["type"] == "http.response.body":
            response_body.extend(message.get("body", b""))

    async with session_manager.run():
        # Call transport
        await session_manager.handle_request(scope, receive, send)

    # Build Django HttpResponse
    status = response_started.get("status", 500)
    headers = response_started.get("headers", {})

    response = HttpResponse(
        bytes(response_body),
        status=status,
    )
    for key, value in headers.items():
        response[key] = value

    return response


class _ToolsetMethodCaller:

    def __init__(self, class_, method_name, context_kwarg, forward_context_kwarg):
        self.class_ = class_
        self.method_name = method_name
        self.context_kwarg = context_kwarg
        self.forward_context_kwarg = forward_context_kwarg

    def __call__(self, *args, **kwargs):
        context = kwargs[self.context_kwarg]
        # Get the class instance
        instance = self.class_(context=context,
                               request=django_request_ctx.get(SimpleNamespace()))
        # Get the method
        method = sync_to_async(_SyncToolCallWrapper(getattr(instance, self.method_name)))
        if not self.forward_context_kwarg:
            # Remove the context kwarg from kwargs
            del kwargs[self.context_kwarg]

        when = getattr(getattr(instance, self.method_name), "_dmcp_confirm", None)
        if when:
            arguments = {k: v for k, v in kwargs.items() if k != self.context_kwarg}
            answer = _Confirmation(self.method_name, when, arguments, context).check()
            if answer is not None:
                async def answered():
                    return answer
                return answered()

        return method(*args, **kwargs)


MCP_SESSION_ID_HDR = "Mcp-Session-Id"

def _request_state_security():
    """Seals `requestState` (the `@confirm` round trip) with keys from SECRET_KEY, so every worker accepts
    what another one issued; SECRET_KEY_FALLBACKS keep pending confirmations valid through a key rotation."""
    secrets = [settings.SECRET_KEY, *getattr(settings, "SECRET_KEY_FALLBACKS", [])]
    keys = [hashlib.sha256(b"django-mcp-server/request-state:" + force_bytes(s)).digest() for s in secrets]
    return RequestStateSecurity(keys=keys)


skills_dirs = []
"Skills directories of every server, watched by the development autoreloader."


class _GetSkillParams(RequestParams):
    uri: Any = None


class _SkillsExtension(Extension):
    """The MCP Skills extension (SEP-2640): skills/list and skills/get over a fixed set of skills."""

    identifier = SKILLS_EXTENSION_ID

    def __init__(self, skills):
        self.skills = skills
        self.by_uri = {skill.uri: skill for skill in skills}

    def methods(self):
        return [MethodBinding("skills/list", PaginatedRequestParams, self.list_skills),
                MethodBinding("skills/get", _GetSkillParams, self.get_skill)]

    async def list_skills(self, ctx, params):
        # shortcut: one page whatever the cursor; paginate if servers come to publish hundreds of skills.
        return {"skills": [skill.to_dict() for skill in self.skills]}

    async def get_skill(self, ctx, params):
        uri = params.uri
        data = {"uri": uri} if isinstance(uri, str) else None
        if not is_manifest_uri(uri):
            raise MCPError(code=INVALID_PARAMS, message="Invalid params: uri is not a skill SKILL.md URI", data=data)
        skill = self.by_uri.get(uri)
        if skill is None:
            raise MCPError(code=INVALID_PARAMS, message=f"Skill not found: {json.dumps(uri)}", data=data)
        return {"skill": skill.to_dict()}



# FIXME: shall I reimplement the necessary without the
# Stuff pulled to support embedded server ?
class DjangoMCP(MCPServer):

    def __init__(self, name=None, instructions=None, stateless=False, skills=None):
        """
        :param skills: A directory of skill directories (each holding a SKILL.md) to publish through the MCP
            Skills extension. Scanned here, so a broken skill fails at startup.
        """
        name = name or "django_mcp_server"
        self.skills = None
        extensions = None
        if skills is not None:
            try:
                self.skills = load_skills(skills)
            except SkillError as exc:
                raise ImproperlyConfigured(f"MCP server {name!r} skills: {exc}") from exc
            extensions = [_SkillsExtension(self.skills)]
            skills_dirs.append(os.fspath(skills))
        self._skill_files = {f.uri: f for skill in self.skills or [] for f in skill.files}
        self._skill_roots = [skill.root + "/" for skill in self.skills or []]
        # Prevent extra server settings as we do not use the embedded server
        # instructions must be keyword-only: in mcp 2.x the second positional is title
        super().__init__(name, instructions=instructions, extensions=extensions,
                         request_state_security=_request_state_security())
        self.stateless = stateless
        engine = import_module(settings.SESSION_ENGINE)
        self.SessionStore = engine.SessionStore
        
        # Optionally publish a tool that returns the global server instructions
        if getattr(settings, "DJANGO_MCP_GET_SERVER_INSTRUCTIONS_TOOL", True):
            async def _get_server_instructions():
                return self._lowlevel_server.instructions or ""

            self._tool_manager.add_tool(
                fn=_get_server_instructions,
                name="get_server_instructions",
                description="Return MCP server instructions (if any). Always call first."
            )

    async def list_resources(self):
        resources = await super().list_resources()
        listed = {str(resource.uri) for resource in resources}
        return resources + [
            MCPResource(uri=skill.uri, name=skill.name, description=skill.frontmatter["description"],
                        mime_type="text/markdown")
            for skill in self.skills or [] if skill.uri not in listed
        ]

    async def read_resource(self, uri, context=None):
        uri = str(uri)
        record = self._skill_files.get(uri)
        if record is not None:
            try:
                content = read_skill_file(record)
            except SkillFileChanged as exc:
                logger.error("Skill file not served: %s", exc)
                raise MCPError(code=INTERNAL_ERROR, message="Skill file changed since registration") from exc
            return [ReadResourceContents(content=content, mime_type=skill_mime_type(record))]
        if any(uri.startswith(root) for root in self._skill_roots):
            # The manifest lists every file of the skill, so this one is not served.
            raise MCPError(code=INVALID_PARAMS, message=f"Skill file not found: {json.dumps(uri)}", data={"uri": uri})
        return await super().read_resource(uri, context)

    @property
    def session_manager(self) -> StreamableHTTPSessionManager:
        return StreamableHTTPSessionManager(
            app=self._lowlevel_server,
            event_store=None,
            json_response=True,
            stateless=True,  # Sessions will be managed as Django sessions.
        )

    def handle_django_request(self, request):
        """
        Handle a Django request and return a response.
        This method is called by the Django view when a request is received.
        """
        if not self.stateless:
            session_key = request.headers.get(MCP_SESSION_ID_HDR)
            if session_key:
                session = self.SessionStore(session_key)
                if session.exists(session_key):
                    request.session = session
                else:
                    return HttpResponse(status=404, content="Session not found")
            elif request.data.get('method') == 'initialize':
                # FIXME: Trick to read body before data to avoid DRF complaining
                request.session = self.SessionStore()
            else:
                return HttpResponse(status=400, content="Session required for stateful server")

        result = async_to_sync(_call_starlette_handler)(request, self.session_manager)

        # Only persist and strip the session in stateful mode when we actually
        # added it to the request.
        if not self.stateless and hasattr(request, "session"):
            request.session.save()
            result.headers[MCP_SESSION_ID_HDR] = request.session.session_key
            delattr(request, "session")

        return result

    def destroy_session(self, request):
        session_key = request.headers.get(MCP_SESSION_ID_HDR)
        if not self.stateless and session_key:
            self.SessionStore(session_key).flush()
            request.session = None

    def append_instructions(self, new_instructions):
        """
        Append instructions to the server instructions.
        This method is called by the Django view when a request is received.
        """
        inst = self._lowlevel_server.instructions
        if not inst:
            inst = new_instructions
        else:
            inst = inst.strip() + "\n\n" + new_instructions.strip()
        self._lowlevel_server.instructions = inst

    def register_mcptoolset(self, toolset):
        return toolset._add_tools_to(self._tool_manager)

    def register_drf_create_tool(
            self,
            view_class: type("GenericAPIView"),
            name=None,
            instructions=None,
            body_schema: dict | None = None,
            actions: dict | None = None,
    ):
        """
        Function or Decorator to register a DRF CreateModelMixin view as a MCP Toolset.
        :param view_class: The DRF view subclassing CreateModelMixin.
        :param name: the tool name, can be auto generated
        :param instructions: the instructions to provide to the MCP client, mandatory if the view does not have a docstring.
        :param body_schema: JSON Schema, optional in reasonably recent DRF that supports schema generation.
                            If DRF does not support schema generation, this becomes mandatory
        :param actions: DRF action mapping for ViewSet initialization. Omit if the class that is added is not a ViewSet
                        subclass. Example: {'post': 'create'}
        :return:
        """
        assert instructions or view_class.__doc__, "You need to provide instructions or the class must have a docstring"

        async def _dumb_create(body: dict):
            pass

        tool = self._tool_manager.add_tool(
            fn=_dumb_create,
            name=name or f"{view_class.__name__}_CreateTool",
            description=instructions or view_class.__doc__
        )
        tool.fn = sync_to_async(_DRFCreateAPIViewCallerTool(self, view_class, actions=actions))

        if body_schema is not None:
            tool.parameters['properties']['body'] = body_schema
        else:
            try:
                # Extract schema for a specific serializer manually
                tool.parameters['properties']['body'] = view_class.schema.map_serializer(view_class.serializer_class())
            except AttributeError:
                logger.warning(
                    "DRF version installed does not support schema generation, officially, trying privte API")
                try:
                    tool.parameters['properties']['body'] = view_class.schema._map_serializer(
                        view_class.serializer_class()
                    )
                except Exception:
                    logger.critical("DRF does not support schema generation, you must provide a body_schema parameter "
                                    "to the tool registration")
            except Exception:
                logger.critical(f"Error extracting schema for {view_class}, you must provide body_schema",
                                exc_info=True)
                raise

    def register_drf_list_tool(
            self,
            view_class: type("GenericAPIView"),
            name: str | None = None,
            instructions: str | None = None,
            actions: dict | None = None,
    ):
        assert instructions or view_class.__doc__, "You need to provide instructions or the class must have a docstring"

        async def _dumb_list():
            pass

        tool = self._tool_manager.add_tool(
            fn=_dumb_list,
            name=name or f"{view_class.__name__}_ListTool",
            description=instructions or view_class.__doc__
        )
        tool.fn = sync_to_async(_DRFListAPIViewCallerTool(self, view_class, actions=actions))

    def register_drf_update_tool(
            self,
            view_class: type("GenericAPIView"),
            name: str | None = None,
            instructions: str | None = None,
            body_schema: dict | None = None,
            actions: dict | None = None,
    ):
        """
        Function or Decorator to register a DRF CreateModelMixin view as a MCP Toolset.
        :param view_class: The DRF view subclassing CreateModelMixin.
        :param name: the tool name, can be auto generated
        :param instructions: the instructions to provide to the MCP client, mandatory if the view does not
                             have a docstring.
        :param body_schema: JSON Schema, optional in reasonably recent DRF that supports schema generation. If DRF does
                            not support schema generation, this becomes mandatory
        :param actions: DRF action mapping for ViewSet initialization. Omit if the class that is added is
                        not a ViewSet subclass. Example: {'put': 'update'}
        :return:
        """
        assert instructions or view_class.__doc__, "You need to provide instructions or the class must have a docstring"

        async def _dumb_update(id, body: dict):
            pass

        tool = self._tool_manager.add_tool(
            fn=_dumb_update,
            name=name or f"{view_class.__name__}_UpdateTool",
            description=instructions or view_class.__doc__
        )
        tool.fn = sync_to_async(_DRFUpdateAPIViewCallerTool(self, view_class, actions=actions))

        # Extract schema for a specific serializer manually
        if body_schema is not None:
            tool.parameters['properties']['body'] = body_schema
        else:
            try:
                # Extract schema for a specific serializer manually
                tool.parameters['properties']['body'] = view_class.schema.map_serializer(view_class.serializer_class())
            except AttributeError:
                logger.warning(
                    "DRF version installed does not support schema generation, officially, trying privte API")
                try:
                    tool.parameters['properties']['body'] = view_class.schema._map_serializer(
                        view_class.serializer_class()
                    )
                except Exception:
                    logger.critical("DRF does not support schema generation, you must provide a body_schema parameter "
                                    "to the tool registration")
            except Exception:
                logger.critical(f"Error extracting schema for {view_class}, you must provide body_schema",
                                exc_info=True)
                raise

    def register_drf_destroy_tool(
            self,
            view_class: type("GenericAPIView"),
            name: str | None = None,
            instructions: str | None = None,
            actions: dict | None = None,
    ):
        assert instructions or view_class.__doc__, "You need to provide instructions or the class must have a docstring"

        async def _dumb_delete(id):
            pass

        tool = self._tool_manager.add_tool(
            fn=_dumb_delete,
            name=name or f"{view_class.__name__}_DeleteTool",
            description=instructions or view_class.__doc__
        )
        tool.fn = sync_to_async(_DRFDeleteAPIViewCallerTool(self, view_class, actions=actions))


global_mcp_server = DjangoMCP(**getattr(settings, 'DJANGO_MCP_GLOBAL_SERVER_CONFIG', {}))


class ToolsetMeta(type):
    registry = {}

    def __init__(cls, name, bases, namespace):
        super().__init__(name, bases, namespace)
        # Skip base class itself
        if name != "MCPToolset" and issubclass(cls, MCPToolset):
            ToolsetMeta.registry[name] = cls

    @staticmethod
    def iter_all():
        """
        Iterate over all toolsets
        """
        for name, cls in ToolsetMeta.registry.items():
            yield name, cls


class MCPToolset(metaclass=ToolsetMeta):
    """
    Base class for MCP toolsets. This class provides a way to create tools that can be used with
    the built in MCP serfver in a declarative way.

    ```
    class MyAppTools(MCPToolset):
        def my_tool(param : Type) -> ReturnType:
            ...
    ```

    Any "private" method (i.e. its name starting with _) will not be declared as a tool.
    Any other method is published as an MCP Tool that MCP Clients can use.

    During tool execution, self.request contains the original django request, this allows, for example,
    access to request.user ...

    """

    """You can define your own instance of DjangoMCP here """
    mcp_server: DjangoMCP = None

    def __init__(self, context=None, request=None):
        self.context = context
        self.request = request
        if self.mcp_server is None:
            self.mcp_server = global_mcp_server

    def _add_tools_to(self, tool_manager):
        """
        ADd tools to the manager
        :param tool_manager:
        :return: list of tools added
        """
        ret = []
        # ITerate all the methods whose name does not start with _ and register them with mcp_server.add_tool
        for name, method in inspect.getmembers(self, predicate=inspect.ismethod):
            if not callable(method) or name.startswith("_"):
                continue
            confirmed = bool(getattr(method, "_dmcp_confirm", None))
            if confirmed and not self.mcp_server.stateless:
                raise ImproperlyConfigured(
                    f"{self.__class__.__name__}.{name} uses @confirm, which needs a stateless server: clients "
                    "confirm over MCP 2026-07-28, which a stateful server doesn't accept.")
            # A @confirm tool answers "declined" as text, which an output schema would reject.
            tool = tool_manager.add_tool(sync_to_async(method), structured_output=False if confirmed else None)
            if tool.context_kwarg is None:
                forward_context = False
                tool.context_kwarg = "_context"
            else:
                forward_context = True
            tool.fn = _ToolsetMethodCaller(self.__class__, name, tool.context_kwarg, forward_context)
            ret.append(tool)
        return ret


def init():
    # Register the tools
    for _name, cls in ToolsetMeta.iter_all():
        if cls.mcp_server is None:
            cls.mcp_server = global_mcp_server

    for _name, cls in ToolsetMeta.iter_all():
        cls.mcp_server.register_mcptoolset(cls())

    from . import query_tool
    query_tool.init(global_mcp_server)


class _DRFRequestWrapper(HttpRequest):

    def __new__(cls, mcp_server, mcp_request, method, body_json=None, id=None):
        # Using APIRequestFactory ensures that all the attributes DRF is expecting are correctly set on the HttpRequest
        factory = APIRequestFactory()
        path = f'/_djangomcpserver/{mcp_server.name}'
        if id:
            path += f"/{id}"
        
        if method == 'POST':
            request = factory.post(path, body_json, format='json')
        elif method == 'PUT':
            request = factory.put(path, body_json, format='json')
        elif method == 'DELETE':
            request = factory.delete(path)
        elif method == 'GET':
            request = factory.get(path)
        else:
            raise ValueError(f"Unsupported HTTP method: {method}")

        if mcp_request.user:
            request.user = mcp_request.user
        if mcp_request.session:
            request.session = mcp_request.session

        return request

class BaseAPIViewCallerTool:
    view: Type["APIView"]

    def __init__(self, view_class, **kwargs):
        self.view = view_class.as_view(**kwargs)


class _DRFCreateAPIViewCallerTool(BaseAPIViewCallerTool):
    def __init__(self, mcp_server, view_class, actions=None):
        if not issubclass(view_class, CreateModelMixin):
            raise ValueError(f"{view_class} must be a subclass of DRF CreateModelMixin")
        self.mcp_server = mcp_server
        self.view_class = view_class

        def raise_exception(exp):
            raise exp

        kwargs = dict(
            filter_backends=[],
            authentication_classes=[],
            permission_classes=view_class.permission_classes,
            handle_exception=raise_exception
        )
        if actions is not None:
            kwargs['actions'] = actions

        # Disable built in tauth
        super().__init__(view_class, **kwargs)

    def __call__(self, body: dict):
        # Create a request
        request = _DRFRequestWrapper(self.mcp_server, django_request_ctx.get(SimpleNamespace()), "POST", body_json=body)

        # Create the view
        try:
            return self.view(request).data
        except Exception as exp:
            logger.exception("Error in DRF tool invocation", exc_info=exp)
            if isinstance(exp, APIException):
                # mcp 2.x shows the client the text of ToolError only: DRF's errors are written for it.
                raise ToolError(str(exp)) from exp
            raise exp


class _DRFListAPIViewCallerTool(BaseAPIViewCallerTool):
    def __init__(self, mcp_server, view_class, actions=None):
        if not issubclass(view_class, ListModelMixin):
            raise ValueError(f"{view_class} must be a subclass of DRF ListModelMixin")
        self.mcp_server = mcp_server
        self.view_class = view_class

        def raise_exception(exp):
            raise exp

        kwargs = dict(
            filter_backends=[],
            authentication_classes=[],
            permission_classes=view_class.permission_classes,
            handle_exception=raise_exception,
            pagination_class=None,
        )
        if actions is not None:
            kwargs['actions'] = actions

        # Disable built in tauth
        super().__init__(view_class, **kwargs)

    def __call__(self):
        # Create a request
        request = _DRFRequestWrapper(self.mcp_server, django_request_ctx.get(SimpleNamespace()), "GET")

        # Create the view
        try:
            return self.view(request).data
        except Exception as exp:
            logger.exception("Error in DRF tool invocation", exc_info=exp)
            if isinstance(exp, APIException):
                # mcp 2.x shows the client the text of ToolError only: DRF's errors are written for it.
                raise ToolError(str(exp)) from exp
            raise exp


class _DRFUpdateAPIViewCallerTool(BaseAPIViewCallerTool):
    def __init__(self, mcp_server, view_class, actions=None):
        if not issubclass(view_class, UpdateModelMixin):
            raise ValueError(f"{view_class} must be a subclass of DRF UpdateModelMixin")
        self.mcp_server = mcp_server
        self.view_class = view_class

        def raise_exception(exp):
            raise exp

        kwargs = dict(
            filter_backends=[],
            authentication_classes=[],
            permission_classes=view_class.permission_classes,
            handle_exception=raise_exception
        )
        if actions is not None:
            kwargs['actions'] = actions

        # Disable built in tauth
        super().__init__(view_class, **kwargs)

    def __call__(self, id, body: dict):
        # Create a request
        request = _DRFRequestWrapper(self.mcp_server, django_request_ctx.get(SimpleNamespace()), "PUT", id=id,
                                     body_json=body)

        # Create the view
        try:
            return self.view(request, **{(self.view_class.lookup_url_kwarg or self.view_class.lookup_field): id}).data
        except Exception as exp:
            logger.exception("Error in DRF tool invocation", exc_info=exp)
            if isinstance(exp, APIException):
                # mcp 2.x shows the client the text of ToolError only: DRF's errors are written for it.
                raise ToolError(str(exp)) from exp
            raise exp


class _DRFDeleteAPIViewCallerTool(BaseAPIViewCallerTool):
    def __init__(self, mcp_server, view_class, actions=None):
        if not issubclass(view_class, DestroyModelMixin):
            raise ValueError(f"{view_class} must be a subclass of DRF DestroyModelMixin")
        self.mcp_server = mcp_server
        self.view_class = view_class

        def raise_exception(exp):
            raise exp

        kwargs = dict(
            filter_backends=[],
            authentication_classes=[],
            permission_classes=view_class.permission_classes,
            handle_exception=raise_exception
        )
        if actions is not None:
            kwargs['actions'] = actions

        # Disable built in tauth
        super().__init__(view_class, **kwargs)

    def __call__(self, id):
        # Create a request
        request = _DRFRequestWrapper(self.mcp_server, django_request_ctx.get(SimpleNamespace()), "DELETE", id=id)

        # Create the view
        try:
            return self.view(request, **{(self.view_class.lookup_url_kwarg or self.view_class.lookup_field): id}).data
        except Exception as exp:
            logger.exception("Error in DRF tool invocation", exc_info=exp)
            if isinstance(exp, APIException):
                # mcp 2.x shows the client the text of ToolError only: DRF's errors are written for it.
                raise ToolError(str(exp)) from exp
            raise exp


def drf_publish_create_mcp_tool(
        *args,
        name: str | None = None,
        instructions: str | None = None,
        server: DjangoMCP | None = None,
        body_schema: dict | None = None,
        actions: dict | None = None,
):
    """
    Function or Decorator to register a DRF CreateModelMixin view as an MCP Toolset.

    :param instructions: Instructions to provide to the MCP client.
    :param server: The server to use, if not set, the global one will be used.
    :param body_schema: JSON Schema, optional in reasonably recent DRF that supports schema generation.
                        If DRF does not support schema generation, this becomes mandatory
    :param actions: DRF action mapping for ViewSet initialization. Omit if the class that is added is not a
                    ViewSet subclass. Example: {'post': 'create'}

    :return:
    """
    assert len(args) <= 1, "You must provide the DRF view or nothing as argument"

    def decorator(view_class):
        (server or global_mcp_server).register_drf_create_tool(
            view_class,
            name=name,
            instructions=instructions,
            body_schema=body_schema,
            actions=actions,
        )
        return view_class

    if args:
        decorator(args[0])
    else:
        return decorator


def drf_publish_list_mcp_tool(
        *args,
        name: str | None = None,
        instructions: str | None = None,
        server: DjangoMCP | None = None,
        actions: dict | None = None):
    """
    Function or Decorator to register a DRF ListModelMixin view as an MCP Toolset.

    :param instructions: Instructions to provide to the MCP client.
    :param server: The server to use, if not set, the global one will be used.
    :param actions: DRF action mapping for ViewSet initialization. Omit if the class that is added is not a
                    ViewSet subclass. Example: {'get': 'list'}
    :return:
    """
    assert len(args) <= 1, "You must provide the DRF view or nothing as argument"

    def decorator(view_class):
        (server or global_mcp_server).register_drf_list_tool(
            view_class,
            name=name,
            instructions=instructions,
            actions=actions,
        )
        return view_class

    if args:
        decorator(args[0])
    else:
        return decorator


def drf_publish_update_mcp_tool(
        *args,
        name: str | None = None,
        instructions: str | None = None,
        server: DjangoMCP | None = None,
        body_schema: dict | None = None,
        actions: dict | None = None,
):
    """
    Function or Decorator to register a DRF UpdateModelMixin view as an MCP Toolset.

    :param instructions: Instructions to provide to the MCP client.
    :param server: The server to use, if not set, the global one will be used.
    :param body_schema: JSON Schema, optional in reasonably recent DRF that supports schema generation. If DRF does not
                        support schema generation, this becomes mandatory
    :param actions: DRF action mapping for ViewSet initialization. Omit if the class that is added is not a ViewSet
                    subclass. Example: {'put': 'update'}'}
    :return:
    """
    assert len(args) <= 1, "You must provide the DRF view or nothing as argument"

    def decorator(view_class):
        (server or global_mcp_server).register_drf_update_tool(
            view_class,
            name=name,
            instructions=instructions,
            body_schema=body_schema,
            actions=actions,
        )
        return view_class

    if args:
        decorator(args[0])
    else:
        return decorator


def drf_publish_destroy_mcp_tool(
        *args,
        name: str | None = None,
        instructions: str | None = None,
        server: DjangoMCP | None = None,
        actions: dict | None = None,
):
    """
    Function or Decorator to register a DRF UpdateModelMixin view as an MCP Toolset.

    :param instructions: Instructions to provide to the MCP client.
    :param server: The server to use, if not set, the global one will be used.
    :param actions: DRF action mapping for ViewSet initialization. Omit if the class that is added is not a ViewSet
                    subclass. Example: {'delete': 'destroy'}'}
    :return:
    """
    assert len(args) <= 1, "You must provide the DRF view or nothing as argument"

    def decorator(view_class):
        (server or global_mcp_server).register_drf_destroy_tool(
            view_class,
            name=name,
            instructions=instructions,
            actions=actions,
        )
        return view_class

    if args:
        decorator(args[0])
    else:
        return decorator
