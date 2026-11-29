"""
Skills (SEP-2640, the `io.modelcontextprotocol/skills` extension): SKILL.md playbooks a server publishes,
which a client lists by name and description and loads only when a task calls for one.

`load_skills(root)` turns every directory under `root` holding a SKILL.md into a skill, following the rules
of the Ruby SDK's `MCP::Skill.from_directory` (which ror-mcp-server serves):

- regular files only: symbolic links and special files are skipped, hard links refused, dotfiles skipped,
  everything else published (editor backups included);
- every directory and file name is a URI segment of unreserved characters (letters, digits, - . _ ~);
- a directory holding its own SKILL.md is a skill of its own, and its files are listed by the enclosing skill too;
- the frontmatter is YAML read under rules every YAML library agrees on (see `parse_frontmatter`);
- at most 512 files and 16 MiB per skill;
- files are read again at request time and refused when they changed since they were scanned.

Request data never reaches the filesystem: files are served from a map of the scanned URIs.
"""
import hashlib
import math
import os
import re
import stat
from dataclasses import dataclass

EXTENSION_ID = "io.modelcontextprotocol/skills"
SCHEME = "skill://"
MANIFEST = "SKILL.md"
MAX_RESOURCES = 512
MAX_TOTAL_SIZE = 16 * 1024 * 1024
NAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_NAME_LENGTH = 64
MAX_DESCRIPTION_LENGTH = 1024
SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")
MIME_TYPES = {".md": "text/markdown"}
MAX_FRONTMATTER_BYTES = 64 * 1024
MAX_FRONTMATTER_DEPTH = 64
MAX_SAFE_INTEGER = 2 ** 53 - 1


class SkillError(ValueError):
    """A skills directory that can't be published; the message names the path."""


class SkillFileChanged(Exception):
    """A skill file differs from what was scanned; the message names the path and is only logged."""


@dataclass(frozen=True)
class SkillFile:
    uri: str
    path: str
    size: int
    digest: str
    dev: int
    ino: int
    text: bool


@dataclass(frozen=True)
class Skill:
    uri: str
    frontmatter: dict
    files: tuple

    @property
    def name(self):
        return self.frontmatter["name"]

    @property
    def root(self):
        return self.uri[:-len("/" + MANIFEST)]

    def to_dict(self):
        """The skill as `skills/list` and `skills/get` send it."""
        return {"uri": self.uri, "frontmatter": self.frontmatter,
                "resources": [{"uri": f.uri, "digest": f.digest, "size": f.size} for f in self.files]}


def load_skills(root):
    """The skills under `root` (a directory of skill directories), ordered by URI. Raises SkillError."""
    root = os.fspath(root)
    try:
        real_root = os.path.realpath(root, strict=True)
    except OSError as exc:
        raise SkillError(f"The skills root {root} cannot be resolved ({type(exc).__name__}).")
    if not os.path.isdir(real_root):
        raise SkillError(f"The skills root {real_root} is not a directory.")
    if os.path.lexists(os.path.join(real_root, MANIFEST)):
        raise SkillError(f"The skills root {real_root} holds a SKILL.md itself; "
                         "pass the directory that contains the skill directories.")
    skills = []
    _scan(real_root, [], skills)
    if not skills:
        raise SkillError(f"No directory holding a SKILL.md was found under {real_root}.")
    return sorted(skills, key=lambda skill: skill.uri)


def is_manifest_uri(uri):
    """Whether `uri` is a structurally valid skill://<path>/SKILL.md URI."""
    if not isinstance(uri, str) or not uri.startswith(SCHEME):
        return False
    parts = uri[len(SCHEME):].split("/")
    return len(parts) >= 2 and parts[-1] == MANIFEST and all(p and p not in (".", "..") for p in parts)


def read_skill_file(record):
    """The content of a scanned file: str for UTF-8 text, bytes otherwise. Raises SkillFileChanged."""
    try:
        with _open_regular(record.path) as (handle, st):
            if (st.st_size != record.size or st.st_dev != record.dev or st.st_ino != record.ino
                    or st.st_nlink > 1):
                raise SkillFileChanged(f"{record.path} changed since registration (inode, size, or link count)")
            data = handle.read(record.size + 1)
    except OSError as exc:
        raise SkillFileChanged(f"{record.path} cannot be read ({type(exc).__name__})")
    if len(data) != record.size or _digest(data) != record.digest:
        raise SkillFileChanged(f"{record.path} changed since registration (content)")
    return data.decode("utf-8") if record.text else data


def mime_type(record):
    return MIME_TYPES.get(os.path.splitext(record.path)[1])


# --- scanning -----------------------------------------------------------------

def _children(directory):
    try:
        return sorted(os.listdir(directory))
    except OSError as exc:
        raise SkillError(f"The directory {directory} cannot be listed ({type(exc).__name__}).")


def _lstat(path):
    try:
        return os.lstat(path)
    except OSError as exc:
        raise SkillError(f"The entry {path} cannot be examined ({type(exc).__name__}).")


def _check_name(name, path):
    if not SEGMENT.fullmatch(name):
        raise SkillError(f"The name of {path} may only use letters, digits, -, ., _, and ~, "
                         "so that it can be a skill:// URI segment.")


def _is_skill_dir(path):
    try:
        return stat.S_ISREG(os.lstat(os.path.join(path, MANIFEST)).st_mode)
    except OSError:
        return False


def _scan(directory, segments, skills):
    for name in _children(directory):
        if name.startswith("."):
            continue
        path = os.path.join(directory, name)
        if not stat.S_ISDIR(_lstat(path).st_mode):
            continue
        _check_name(name, path)
        if _is_skill_dir(path):
            skills.append(_collect(path, segments + [name], skills))
        else:
            _scan(path, segments + [name], skills)


def _collect(directory, segments, skills):
    root_uri = SCHEME + "/".join(segments)
    walk = {"records": {}, "manifest_uri": f"{root_uri}/{MANIFEST}", "manifest": None, "budget": MAX_TOTAL_SIZE}
    _walk(directory, segments, walk, skills)
    if walk["manifest"] is None:
        raise SkillError(f"The SKILL.md of {directory} disappeared while the directory was being scanned.")
    try:
        frontmatter = parse_frontmatter(walk["manifest"])
    except SkillError as exc:
        raise SkillError(f"The frontmatter of {os.path.join(directory, MANIFEST)} cannot be read ({exc})")

    try:
        _check_frontmatter(frontmatter, segments[-1])
    except SkillError as exc:
        raise SkillError(f"{directory}: {exc}")
    files = tuple(walk["records"][uri] for uri in sorted(walk["records"]))
    if len(files) > MAX_RESOURCES:
        raise SkillError(f"{directory}: a skill may hold at most {MAX_RESOURCES} files.")
    return Skill(uri=walk["manifest_uri"], frontmatter=frontmatter, files=files)


def _check_frontmatter(frontmatter, directory_name):
    for field in ("name", "description"):
        if not isinstance(frontmatter.get(field), str) or not frontmatter[field]:
            raise SkillError(f"The frontmatter must hold a non-empty string under {field}.")
    name = frontmatter["name"]
    if name != directory_name:
        raise SkillError(f"The frontmatter name {name!r} must equal the directory name {directory_name!r}.")
    if len(name) > MAX_NAME_LENGTH or not NAME_PATTERN.fullmatch(name):
        raise SkillError(f"The frontmatter name must be 1 to {MAX_NAME_LENGTH} lowercase letters, digits, "
                         "and single hyphens between them.")
    if len(frontmatter["description"]) > MAX_DESCRIPTION_LENGTH:
        raise SkillError(f"The frontmatter description must hold at most {MAX_DESCRIPTION_LENGTH} characters.")


def _walk(directory, segments, walk, skills):
    for name in _children(directory):
        if name.startswith("."):
            continue
        path = os.path.join(directory, name)
        mode = _lstat(path).st_mode
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            continue
        _check_name(name, path)
        child = segments + [name]
        if stat.S_ISDIR(mode):
            if _is_skill_dir(path):
                # A nested skill is published on its own, and its files are files of the enclosing skill too.
                nested = _collect(path, child, skills)
                skills.append(nested)
                for record in nested.files:
                    _spend(walk, record.size, record.path)
                    walk["records"][record.uri] = record
            else:
                _walk(path, child, walk, skills)
        else:
            uri = SCHEME + "/".join(child)
            record, data = _capture(path, uri, walk)
            walk["records"][uri] = record
            if uri == walk["manifest_uri"]:
                walk["manifest"] = data


def _spend(walk, size, path):
    if size > walk["budget"]:
        raise SkillError(f"{path} takes the skill past the {MAX_TOTAL_SIZE} byte limit of SEP-2640.")
    walk["budget"] -= size


def _capture(path, uri, walk):
    # The path comes from the resolved root, so it must resolve to itself: a directory swapped for a link
    # since lstat would make it name another file.
    if os.path.realpath(path) != path:
        raise SkillError(f"{path} is not the file its path names.")
    try:
        with _open_regular(path) as (handle, st):
            if st.st_nlink > 1:
                raise SkillError(f"{path} has more than one hard link.")
            current = os.stat(path)
            if os.path.realpath(path) != path or (current.st_dev, current.st_ino) != (st.st_dev, st.st_ino):
                raise SkillError(f"{path} is not the file its path names.")
            if st.st_size > walk["budget"]:
                raise SkillError(f"{path} takes the skill past the {MAX_TOTAL_SIZE} byte limit of SEP-2640.")
            data = handle.read(walk["budget"] + 1)
    except OSError as exc:
        raise SkillError(f"{path} cannot be read ({type(exc).__name__}).")
    _spend(walk, len(data), path)
    try:
        data.decode("utf-8")
        text = True
    except UnicodeDecodeError:
        text = False
    record = SkillFile(uri=uri, path=path, size=len(data), digest=_digest(data), dev=st.st_dev, ino=st.st_ino,
                       text=text)
    return record, data


class _open_regular:
    """Opens a regular file without following a link in its last component; yields (binary file, fstat)."""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        if not hasattr(os, "O_NOFOLLOW") and os.path.islink(self.path):
            raise OSError(f"{self.path} is a symbolic link")
        fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
        self.handle = os.fdopen(fd, "rb")
        st = os.fstat(self.handle.fileno())
        if not stat.S_ISREG(st.st_mode):
            self.handle.close()
            raise OSError(f"{self.path} is not a regular file")
        return self.handle, st

    def __exit__(self, *exc):
        self.handle.close()


def _digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


# --- frontmatter --------------------------------------------------------------

_BOM = b"\xef\xbb\xbf"
_UNICODE_BREAKS = re.compile("[\x85  ]")  # line breaks in YAML 1.1 only
_CORE_FLOAT = re.compile(r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?")


def parse_frontmatter(data):
    """
    The frontmatter of a SKILL.md (bytes) as a dict of JSON values. A client compares it with what it reads
    from the file itself, possibly with a YAML 1.2 library, so the block must read the same everywhere: one
    implicit document, no directives, tags, anchors, aliases or merge keys, string keys, and no plain scalar
    whose YAML 1.1 reading (PyYAML's) differs from its YAML 1.2 core-schema reading (`yes`, `017`,
    `2024-01-01`: quote those).
    """
    try:
        import yaml
    except ImportError:
        raise SkillError("PyYAML is required to read skills: pip install django-mcp-server[skills]")
    block = _extract(data)
    try:
        _check_events(yaml, yaml.parse(block, Loader=yaml.SafeLoader))
        value = yaml.safe_load(block)
    except yaml.YAMLError:
        raise SkillError("not valid YAML")
    if not isinstance(value, dict):
        raise SkillError("not a YAML mapping")
    _check_json(value, 0)
    return value


def _extract(data):
    if data.startswith(_BOM):
        data = data[len(_BOM):]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SkillError("not UTF-8")
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
    if not lines or not _delimiter(lines[0]) or not lines[0].endswith("\n") or _foreign_break(lines[0]):
        raise SkillError("SKILL.md must start with a --- line")
    block = []
    size = 0
    for line in lines[1:]:
        if _foreign_break(line):
            raise SkillError("a carriage return or a YAML 1.1-only line break inside the frontmatter")
        if _delimiter(line):
            return "".join(block)
        block.append(line)
        size += len(line.encode("utf-8"))
        if size > MAX_FRONTMATTER_BYTES:
            raise SkillError(f"the frontmatter is over {MAX_FRONTMATTER_BYTES} bytes")
    raise SkillError("the frontmatter has no closing --- line")


def _delimiter(line):
    for ending in ("\r\n", "\n", "\r"):
        if line.endswith(ending):
            line = line[:-len(ending)]
            break
    return line == "---"


def _foreign_break(line):
    return "\r" in line.removesuffix("\r\n") or bool(_UNICODE_BREAKS.search(line))


def _check_events(yaml, events):
    stack = []  # per open collection: [is_mapping, keys seen, next scalar is a key]
    documents = 0
    for event in events:
        if isinstance(event, yaml.DocumentStartEvent):
            documents += 1
            if documents > 1 or event.explicit or event.version or event.tags:
                raise SkillError("one implicit YAML document without directives or --- markers")
            continue
        if isinstance(event, yaml.DocumentEndEvent):
            if event.explicit:
                raise SkillError("no ... document end marker")
            continue
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise SkillError("no anchors or aliases")
        if isinstance(event, (yaml.ScalarEvent, yaml.CollectionStartEvent)):
            if event.tag is not None:
                raise SkillError("no YAML tags")
            if not stack and not isinstance(event, yaml.MappingStartEvent):
                raise SkillError("not a YAML mapping")
            is_key = bool(stack) and stack[-1][0] and stack[-1][2]
            if stack and stack[-1][0]:
                stack[-1][2] = not stack[-1][2]
            if is_key:
                if not isinstance(event, yaml.ScalarEvent):
                    raise SkillError("keys must be strings")
                if event.style is None and (_divergent(yaml, event.value)
                                            or not isinstance(_core_value(event.value), str)):
                    raise SkillError(f"the key {event.value!r} must be a string (quote it)")
                if event.value == "<<" or event.value in stack[-1][1]:
                    raise SkillError(f"the key {event.value!r} is a merge key or appears twice")
                stack[-1][1].add(event.value)
            elif isinstance(event, yaml.ScalarEvent) and event.style is None and _divergent(yaml, event.value):
                raise SkillError(f"{event.value!r} reads differently in YAML 1.1 and 1.2 (quote it)")
            if isinstance(event, yaml.CollectionStartEvent):
                stack.append([isinstance(event, yaml.MappingStartEvent), set(), True])
                if len(stack) > MAX_FRONTMATTER_DEPTH:
                    raise SkillError("nested too deep")
        elif isinstance(event, yaml.CollectionEndEvent):
            stack.pop()


def _core_value(text):
    """A plain scalar under the YAML 1.2 core schema."""
    if text in ("", "~", "null", "Null", "NULL"):
        return None
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if re.fullmatch(r"[-+]?[0-9]+", text):
        return int(text, 10)
    if re.fullmatch(r"0o[0-7]+", text):
        return int(text[2:], 8)
    if re.fullmatch(r"0x[0-9a-fA-F]+", text):
        return int(text[2:], 16)
    if re.fullmatch(r"[-+]?\.(?:inf|Inf|INF)", text):
        return -math.inf if text.startswith("-") else math.inf
    if re.fullmatch(r"\.(?:nan|NaN|NAN)", text):
        return math.nan
    if _CORE_FLOAT.fullmatch(text):
        return float(text)
    return text


def _divergent(yaml, text):
    """Whether PyYAML (YAML 1.1) reads a plain scalar differently from the YAML 1.2 core schema."""
    tag = yaml.resolver.Resolver().resolve(yaml.ScalarNode, text, (True, False))
    yaml11 = yaml.SafeLoader("").construct_object(yaml.ScalarNode(tag, text))
    yaml12 = _core_value(text)
    if type(yaml11) is not type(yaml12):
        return True
    if isinstance(yaml12, float) and math.isnan(yaml12):
        return not math.isnan(yaml11)
    return yaml11 != yaml12


def _check_json(value, depth):
    if depth > MAX_FRONTMATTER_DEPTH:
        raise SkillError("nested too deep")
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise SkillError(f"{value} is too large for JSON")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SkillError(f"{value} is not a JSON number")
        return
    if isinstance(value, list):
        for item in value:
            _check_json(item, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise SkillError(f"the key {key!r} must be a string")
            _check_json(item, depth + 1)
        return
    raise SkillError(f"{value!r} is not a JSON value")
