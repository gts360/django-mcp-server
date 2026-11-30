from django.db.models import Q
from django.test import TestCase

from .models import Bird, Location, City
from mcp_server import query_tool


class JSONQueryTest(TestCase):

    def setUp(self):
        cities = City.objects.bulk_create([
            City(name='New York', country='USA'),
            City(name='Paris', country='FRA')
        ])
        locs = Location.objects.bulk_create([
            Location(name='Park', description='A large park', city=cities[0]),
            Location(name='Forest', description='A dense forest', city=cities[1]),
            Location(name='Beach', description='A sunny beach', city=cities[0]),
        ])
        Bird.objects.bulk_create([
            Bird(location=locs[0], species='Sparrow', count=5),
            Bird(location=locs[0], species='Robin', count=3),
            Bird(location=locs[1], species='Eagle', count=2),
            Bird(location=locs[1], species='Hawk', count=4),
            Bird(location=locs[2], species='Seagull', count=10),
            Bird(location=locs[2], species='Pelican', count=7),
            Bird(location=locs[0], species='Pigeon', count=8),
            Bird(location=locs[1], species='Falcon', count=6),
            Bird(location=locs[2], species='Dove', count=1),
        ])

    def test_gen_schema(self):
        self.assertEqual(query_tool.generate_json_schema(Bird),
                         {
                             'description': 'Inventory of observation of a certain species of birds',
                             '$jsonSchema': {
                                 'bsonType': 'object',
                                 'properties': {
                                    'id': {
                                        'description': 'Primary unique identifier for this model',
                                        'bsonType': 'int'
                                    },
                                    'location': {
                                        'bsonType': 'objectId',
                                        'description': 'Reference to Location: The location of the observation',
                                        'ref': 'Location'
                                    },
                                    'species': {'bsonType': 'string'},
                                    'count': {'bsonType': 'int'}
                                 },
                                'required': ['species', 'count']}
                            }
                         )

    def _assert_bird_jsonquery_match(self, expectedqs, pipeline, count=None, **kwargs):
        birds = query_tool.apply_json_mango_query(Bird.objects.all().order_by("id"), pipeline, **kwargs)
        birds = list(birds)
        self.assertListEqual(list(expectedqs.values().order_by("id")), birds)
        if count is not None:
            self.assertEqual(count, len(birds))

    def test_query(self):
        # Test the query method
        birds = query_tool.apply_json_mango_query(Bird.objects.all(), [])
        birds = list(birds)
        self.assertEqual(Bird.objects.all().count(), len(birds))

        self._assert_bird_jsonquery_match(Bird.objects.filter(species__regex=".*r.*"),
        [
                {
                    "$match": {
                        "species": { "$regex": ".*r.*" }
                    }
                }
            ])

        self._assert_bird_jsonquery_match(Bird.objects.filter(species__regex=".*r.*"),
                                       [
                                              {
                                                  "$match": {
                                                      "species": {"$regex": ".*r.*"}
                                                  }
                                              }
                                          ])

        self._assert_bird_jsonquery_match(Bird.objects.filter(species__regex=".*r.*", count__gte=5),
                                          [
                                              {
                                                  "$match": {
                                                      "species": {"$regex": ".*r.*"},
                                                      "count": {"$gte": 5}
                                                  }
                                              }
                                          ], 1)

        self._assert_bird_jsonquery_match(Bird.objects.filter(Q(species__regex=".*r.*", count__gte=5)|Q(count__lt=3)),
                                          [
                                              {
                                                  "$match": {
                                                      "$or": [
                                                          { "species": {"$regex": ".*r.*"} },
                                                          { "count": {"$lt": 3} }
                                                    ]
                                                  }
                                              }
                                          ], 3)

    def test_query_with_lookup(self):
        self._assert_bird_jsonquery_match(
            Bird.objects.filter(Q(location__name="Forest") | Q(count__lt=3)),
            [
                {
                    "$lookup": {
                        "from": "location",
                        "localField": "location",
                        "foreignField": "_id",
                        "as": "loc"
                    }
                },
                {
                    "$match": {
                        "$or": [
                            {"count": {"$lt": 3}},
                            {"loc.name": "Forest"}
                        ]
                    }
                }
            ], 4)

        self._assert_bird_jsonquery_match(
            Bird.objects.filter(Q(location__city__country="USA")),
            [
                {
                    "$lookup": {
                        "from": "location",
                        "localField": "location",
                        "foreignField": "_id",
                        "as": "loc"
                    }
                },{
                    "$lookup": {
                        "from": "city",
                        "localField": "loc.city",
                        "foreignField": "_id",
                        "as": "city"
                    }
                },
                {
                    "$match": {"city.country": "USA"}
                }
            ], 6)

    def test_projection(self):
        res = query_tool.apply_json_mango_query(
            Bird.objects.all(),[
                {
                    "$lookup": {
                        "from": "location",
                        "localField": "location",
                        "foreignField": "_id",
                        "as": "loc"
                    }
                },{
                    "$lookup": {
                        "from": "city",
                        "localField": "loc.city",
                        "foreignField": "_id",
                        "as": "city"
                    }
                },
                {
                    "$match": {
                        "species": "Eagle"
                    }
                },
                {
                    "$project": {
                        "_id": 0,
                        "species": 1,
                        "country": "$city.country",
                    }
                }
            ]
        )

        res = list(res)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]['species'], "Eagle")
        self.assertEqual(res[0]['country'], "FRA")


    def test_fulltext_search_stage(self):
        self._assert_bird_jsonquery_match(
            Bird.objects.filter(species__in=['Falcon','Eagle']), [
                {
                    "$search": {
                        "text": {
                            "query": "For l"
                        }
                    }
                }
            ],
            text_search_fields=['species','location__name']
        )

    def test_fulltext_search_match_text_op(self):
        res = self._assert_bird_jsonquery_match(
            Bird.objects.filter(species__in=['Falcon','Eagle']), [
                {
                    "$match": {
                        "$text": {
                            "$search": "l fore"
                        }
                    }
                }
            ],
            text_search_fields=['species','location__name']
        )

    def test_group_aggregations(self):
        pipeline = [
            {
                "$lookup": {
                    "from": "location",
                    "localField": "location",
                    "foreignField": "_id",
                    "as": "loc"
                }
            },
            {
                "$lookup": {
                    "from": "city",
                    "localField": "loc.city",
                    "foreignField": "_id",
                    "as": "city"
                }
            },{
                "$group": {
                    "_id": "$city.country",
                    "total": {"$sum": "$count"},
                    "average": {"$avg": "$count"},
                    "max_count": {"$max": "$count"},
                    "min_count": {"$min": "$count"},
                    "count": {"$count": 1}
                }
            }
        ]
        result = query_tool.apply_json_mango_query(Bird.objects.all(), pipeline)
        result = list(result)
        self.assertEqual(len(result), 2)  # Expect 2 distinct countries
        for row in result:
            self.assertTrue("city" in row and "country" in row["city"])
            self.assertEqual(set(row.keys()), {"total", "average", "count", "max_count", "min_count", "city"})
            if row["city"]["country"] == "USA":
                self.assertEqual(34, row["total"])
                self.assertEqual(10, row["max_count"])
                self.assertEqual(1, row["min_count"])
                self.assertEqual(6, row["count"] )
                self.assertEqual(5.666666666666667, row["average"])


    def test_group_aggregations(self):
        pipeline = [
            {
                "$lookup": {
                    "from": "location",
                    "localField": "location",
                    "foreignField": "_id",
                    "as": "loc"
                }
            },
            {
                "$lookup": {
                    "from": "city",
                    "localField": "loc.city",
                    "foreignField": "_id",
                    "as": "city"
                }
            },{
                "$group": {
                    "_id": None,
                    "total": {"$sum": "$count"},
                    "average": {"$avg": "$count"},
                    "max_count": {"$max": "$count"},
                    "min_count": {"$min": "$count"},
                    "count": {"$count": 1}
                }
            }
        ]
        result = query_tool.apply_json_mango_query(Bird.objects.all(), pipeline)
        result = list(result)
        self.assertEqual(len(result), 1)  # Expect 2 distinct countries
        row = result[0]
        self.assertEqual(set(row.keys()), {"total", "average", "count", "max_count", "min_count"})
        self.assertEqual(46, row["total"])
        self.assertEqual(10, row["max_count"])
        self.assertEqual(1, row["min_count"])
        self.assertEqual(9, row["count"] )
        self.assertEqual(5.111111111111111, row["average"])
        
        
    def test_group_multi_aggregations(self):
        # Add a location in france ot have more interesting stats
        loc=Location.objects.create(
            name="Place Broglie",
            city= City.objects.create(name='Strasbourg', country='FRA')
        )

        Bird.objects.bulk_create([
            Bird(location=loc, species='Sparrow', count=3),
            Bird(location=loc, species='Sparrow', count=5),
        ])
        pipeline = [
            {
                "$lookup": {
                    "from": "location",
                    "localField": "location",
                    "foreignField": "_id",
                    "as": "loc"
                }
            },
            {
                "$lookup": {
                    "from": "city",
                    "localField": "loc.city",
                    "foreignField": "_id",
                    "as": "city"
                }
            },{
                "$group": {
                    "_id": {
                        "country": "$city.country",
                        "species": "$species"
                    },
                    "total": {"$sum": "$count"},
                    "average": {"$avg": "$count"},
                    "max_count": {"$max": "$count"},
                    "min_count": {"$min": "$count"},
                    "count": {"$count": 1}
                }
            }
        ]
        result = query_tool.apply_json_mango_query(Bird.objects.all(), pipeline)
        result = list(result)
        print(result)
        self.assertEqual(len(result), len(set(Bird.objects.values_list("location__city__country","species"))))  # Expect 2 distinct countries/species combinations

        row = next(res for res in result if res["_id"]["country"] == "FRA" and res["_id"]["species"]=="Sparrow")

        self.assertEqual(set(row.keys()), {"_id", "total", "average", "count", "max_count", "min_count"})
        self.assertEqual(8, row["total"])
        self.assertEqual(5, row["max_count"])
        self.assertEqual(3, row["min_count"])
        self.assertEqual(2, row["count"] )
        self.assertEqual(4, row["average"])

class _Collection:
    """Stands in for a ModelQueryToolset instance: a model, its published fields and its rows."""

    def __init__(self, model, queryset=None, exclude=()):
        self.model = model
        self.queryset = queryset
        self.exclude = exclude

    def get_query_fields(self):
        fields = {}
        for f in self.model._meta.concrete_fields:
            if f.name not in self.exclude:
                fields[f.name] = fields[f.attname] = f
        return fields

    def get_queryset(self):
        return self.queryset if self.queryset is not None else self.model.objects.all()


class PublishedCollectionsTest(TestCase):
    """apply_json_mango_query given the server's collections: published fields and scopes hold."""

    setUp = JSONQueryTest.setUp

    def query(self, pipeline, **collections):
        cols = {"bird": _Collection(Bird), "location": _Collection(Location), "city": _Collection(City)}
        cols.update(collections)
        return list(query_tool.apply_json_mango_query(cols["bird"].get_queryset(), pipeline, collections=cols))

    LOOKUPS = [
        {"$lookup": {"from": "location", "localField": "location", "foreignField": "_id", "as": "loc"}},
        {"$lookup": {"from": "city", "localField": "loc.city", "foreignField": "_id", "as": "city"}},
    ]

    def test_lookup_through_scoped_collection(self):
        # Forest is outside the location scope: its birds stay, their location and city read as null.
        rows = self.query(self.LOOKUPS + [{"$sort": {"id": 1}}, {"$project": {"species": 1, "loc": "$loc.name", "country": "$city.country"}}],
                          location=_Collection(Location, Location.objects.exclude(name="Forest")))
        self.assertEqual(len(rows), Bird.objects.count())
        by_species = {r["species"]: r for r in rows}
        self.assertEqual(by_species["Eagle"], {"species": "Eagle", "loc": None, "country": None})
        self.assertEqual(by_species["Sparrow"], {"species": "Sparrow", "loc": "Park", "country": "USA"})

    def test_lookup_through_sliced_scope(self):
        rows = self.query(self.LOOKUPS[:1] + [{"$match": {"loc.name": {"$ne": None}}}, {"$project": {"loc": "$loc.name"}}],
                          location=_Collection(Location, Location.objects.order_by("id")[:1]))
        self.assertEqual({r["loc"] for r in rows}, {"Park"})

    def test_unpublished_field_is_refused(self):
        bird = _Collection(Bird, exclude=("count",))
        for pipeline in ([{"$match": {"count": 5}}], [{"$sort": {"count": 1}}], [{"$project": {"count": 1}}],
                         [{"$match": {"location__name": "Park"}}]):
            with self.assertRaisesRegex(ValueError, "Cannot resolve keyword"):
                self.query(pipeline, bird=bird)
        self.assertNotIn("count", self.query([{"$limit": 1}], bird=bird)[0])

    def test_sort_before_group(self):
        rows = self.query([{"$sort": {"count": -1}}, {"$limit": 4}, {"$group": {"_id": "$location", "n": {"$sum": 1}}}])
        # A $sort before $group must not split the groups by the sorted column.
        self.assertEqual(sum(r["n"] for r in rows), 4)
        self.assertEqual(len(rows), len({r["location"] for r in rows}))


import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.test import RequestFactory

from mcp_server.djangomcp import DjangoMCP
from mcp_server.views import MCPServerStreamableHttpView

MODERN_META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {},
               "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"}}


class SkillsTest(TestCase):
    """`skills=` publishes SKILL.md playbooks through the MCP Skills extension (SEP-2640)."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def skill(self, name, frontmatter=None, body="Steps.", root=None):
        directory = (root or self.root) / name
        directory.mkdir(parents=True)
        frontmatter = frontmatter if frontmatter is not None else f"name: {name}\ndescription: How to {name}."
        (directory / "SKILL.md").write_text(f"---\n{frontmatter}\n---\n\n{body}\n")
        return directory

    def rpc(self, server, method, params=None, session=None, modern=True):
        params = dict(params or {})
        headers = {"HTTP_ACCEPT": "application/json, text/event-stream"}
        if modern:
            params["_meta"] = MODERN_META
            headers.update(HTTP_MCP_PROTOCOL_VERSION="2026-07-28", HTTP_MCP_METHOD=method)
            if "uri" in params:
                headers["HTTP_MCP_NAME"] = params["uri"]
        if session:
            headers["HTTP_MCP_SESSION_ID"] = session
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        view = MCPServerStreamableHttpView.as_view(mcp_server=server)
        response = view(RequestFactory().post("/mcp", body, content_type="application/json", **headers))
        return json.loads(response.content), response

    def server(self, skills=None, stateless=True):
        return DjangoMCP("ops", stateless=stateless, skills=self.root if skills is None else skills)

    def test_advertises_lists_and_serves_the_skill(self):
        self.skill("order-report", body="Group orders by status.")
        server = self.server()

        discover, _ = self.rpc(server, "server/discover")
        self.assertIn("io.modelcontextprotocol/skills", discover["result"]["capabilities"]["extensions"])

        listed = self.rpc(server, "skills/list")[0]["result"]["skills"]
        self.assertEqual([s["uri"] for s in listed], ["skill://order-report/SKILL.md"])
        self.assertEqual(listed[0]["frontmatter"], {"name": "order-report", "description": "How to order-report."})

        read = self.rpc(server, "resources/read", {"uri": "skill://order-report/SKILL.md"})[0]
        self.assertIn("Group orders by status.", read["result"]["contents"][0]["text"])
        self.assertEqual(read["result"]["contents"][0]["mimeType"], "text/markdown")

        got = self.rpc(server, "skills/get", {"uri": "skill://order-report/SKILL.md"})[0]
        self.assertEqual(got["result"]["skill"], listed[0])

    def test_supporting_files_digests_and_listing(self):
        directory = self.skill("order-report")
        (directory / "example.json").write_bytes(b'{"status": "paid"}\r\n')
        (directory / "logo.bin").write_bytes(b"\xff\x00\xfe")
        (directory / ".hidden").write_text("not published")
        os.symlink(directory / "example.json", directory / "link.json")
        server = self.server()

        entry = self.rpc(server, "skills/list")[0]["result"]["skills"][0]
        files = {r["uri"]: r for r in entry["resources"]}
        self.assertEqual(sorted(files), ["skill://order-report/SKILL.md", "skill://order-report/example.json",
                                         "skill://order-report/logo.bin"])
        raw = (directory / "example.json").read_bytes()
        self.assertEqual(files["skill://order-report/example.json"],
                         {"uri": "skill://order-report/example.json", "size": len(raw),
                          "digest": "sha256:" + hashlib.sha256(raw).hexdigest()})

        blob = self.rpc(server, "resources/read", {"uri": "skill://order-report/logo.bin"})[0]
        self.assertEqual(blob["result"]["contents"][0]["blob"], "/wD+")

        # Only the manifest is listed as a resource; supporting files are read through it.
        resources = self.rpc(server, "resources/list")[0]["result"]["resources"]
        self.assertEqual([(r["uri"], r["mimeType"]) for r in resources], [("skill://order-report/SKILL.md", "text/markdown")])

    def test_nested_skill_is_published_and_listed_by_the_enclosing_one(self):
        outer = self.skill("reports")
        self.skill("monthly", root=outer)
        skills = {s["uri"]: s for s in self.rpc(self.server(), "skills/list")[0]["result"]["skills"]}
        self.assertEqual(sorted(skills), ["skill://reports/SKILL.md", "skill://reports/monthly/SKILL.md"])
        self.assertIn("skill://reports/monthly/SKILL.md", [r["uri"] for r in skills["skill://reports/SKILL.md"]["resources"]])

    def test_refused_uris(self):
        self.skill("order-report")
        server = self.server()
        for method, uri, message in [("skills/get", "skill://other/SKILL.md", "Skill not found"),
                                     ("skills/get", "skill://order-report/notes.md", "not a skill SKILL.md URI"),
                                     ("resources/read", "skill://order-report/../secret", "Skill file not found"),
                                     ("resources/read", "skill://order-report/missing.md", "Skill file not found")]:
            error = self.rpc(server, method, {"uri": uri})[0]["error"]
            self.assertEqual((error["code"], error["data"]), (-32602, {"uri": uri}), uri)
            self.assertIn(message, error["message"])

    def test_changed_file_is_refused(self):
        directory = self.skill("order-report")
        server = self.server()
        (directory / "SKILL.md").write_text("---\nname: order-report\ndescription: Edited.\n---\n")
        with self.assertLogs("mcp_server.djangomcp", "ERROR"):
            error = self.rpc(server, "resources/read", {"uri": "skill://order-report/SKILL.md"})[0]["error"]
        self.assertEqual(error["code"], -32603)
        self.assertEqual(error["message"], "Skill file changed since registration")

    def test_server_without_skills_is_unchanged(self):
        capabilities = self.rpc(DjangoMCP("plain", stateless=True), "server/discover")[0]["result"]["capabilities"]
        self.assertNotIn("extensions", capabilities)

    def test_two_servers_publish_a_skill_of_the_same_name(self):
        self.skill("order-report", root=self.root / "a")
        self.skill("order-report", root=self.root / "b")
        for sub in ("a", "b"):
            self.assertEqual(len(self.rpc(self.server(self.root / sub), "skills/list")[0]["result"]["skills"]), 1)

    def test_stateful_server_serves_skills_without_advertising_them(self):
        # 2026-07-28 clients can't reach a stateful server (no session), and 2025-xx has no extensions.
        self.skill("order-report")
        server = self.server(stateless=False)
        init = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}
        result, response = self.rpc(server, "initialize", init, modern=False)
        self.assertNotIn("extensions", result["result"]["capabilities"])
        session = response.headers["Mcp-Session-Id"]
        listed = self.rpc(server, "skills/list", session=session, modern=False)[0]["result"]["skills"]
        self.assertEqual(len(listed), 1)

    def test_broken_skills_fail_at_startup_naming_the_server(self):
        cases = {
            "a name that differs from its directory": ("order-report", "name: other-name\ndescription: x."),
            "no description": ("order-report", "name: order-report"),
            "a name breaking the naming rules": ("Order_Report", "name: Order_Report\ndescription: x."),
            "a YAML 1.1 boolean": ("order-report", "name: order-report\ndescription: x.\nenabled: yes"),
            "a date": ("order-report", "name: order-report\ndescription: x.\nsince: 2024-01-01"),
            "an alias": ("order-report", "name: order-report\ndescription: &d x.\nsummary: *d"),
            "a tag": ("order-report", "name: order-report\ndescription: !!str x."),
            "a duplicate key": ("order-report", "name: order-report\ndescription: x.\ndescription: y."),
        }
        for problem, (directory, frontmatter) in cases.items():
            with self.subTest(problem):
                shutil.rmtree(self.root)
                self.root.mkdir()
                self.skill(directory, frontmatter)
                with self.assertRaisesRegex(ImproperlyConfigured, "MCP server 'ops' skills:"):
                    self.server()

    def test_quoted_values_and_yaml_1_2_safe_scalars_are_kept(self):
        self.skill("order-report", "name: order-report\ndescription: x.\nenabled: 'yes'\nsince: '2024-01-01'\n"
                                   "allowed-tools: [query_data_collections]\nlimit: 10\nratio: 0.5\nextra: null")
        frontmatter = self.server().skills[0].frontmatter
        self.assertEqual(frontmatter["enabled"], "yes")
        self.assertEqual(frontmatter["since"], "2024-01-01")
        self.assertEqual(frontmatter["allowed-tools"], ["query_data_collections"])
        self.assertEqual((frontmatter["limit"], frontmatter["ratio"], frontmatter["extra"]), (10, 0.5, None))

    def test_bad_skills_roots(self):
        with self.assertRaisesRegex(ImproperlyConfigured, "No directory holding a SKILL.md"):
            self.server()
        (self.root / "SKILL.md").write_text("---\nname: x\ndescription: x.\n---\n")
        with self.assertRaisesRegex(ImproperlyConfigured, "holds a SKILL.md itself"):
            self.server()
        with self.assertRaisesRegex(ImproperlyConfigured, "cannot be resolved"):
            self.server(self.root / "missing")

    def test_hard_link_is_refused(self):
        directory = self.skill("order-report")
        os.link(directory / "SKILL.md", self.root / "elsewhere.md")
        with self.assertRaisesRegex(ImproperlyConfigured, "more than one hard link"):
            self.server()

    def test_missing_pyyaml_is_explained(self):
        self.skill("order-report")
        with mock.patch.dict(sys.modules, {"yaml": None}):
            with self.assertRaisesRegex(ImproperlyConfigured, "PyYAML is required to read skills: pip install pyyaml"):
                self.server()

    def test_mcp_skill_command_writes_a_skill_that_loads(self):
        call_command("mcp_skill", "order-report", dir=str(self.root), stdout=open(os.devnull, "w"))
        self.assertEqual((self.root / ".gitignore").read_text(), "*~\n")
        self.assertEqual(self.server().skills[0].name, "order-report")


from django.conf import settings

from mcp_server import MCPToolset, confirm


class ConfirmTest(TestCase):
    """`@confirm` asks the user before a tool runs, through an `input_required` result (SEP-2322)."""

    def setUp(self):
        self.runs = []
        runs = self.runs
        self.server = DjangoMCP("ops", stateless=True)

        class RefundTools(MCPToolset):
            mcp_server = self.server

            @confirm
            def refund_order(self, order_id: int) -> str:
                runs.append(order_id)
                return f"refunded {order_id}"

            @confirm(when=lambda args: args["amount"] > 100)
            def refund(self, order_id: int, amount: float) -> str:
                runs.append((order_id, amount))
                return "refunded"

            @confirm
            def annotate(self, note: str) -> str:
                return "noted"

        self.server.register_mcptoolset(RefundTools())

    def call(self, name, arguments, elicitation=True, state=None, answer=None, server=None):
        meta = dict(MODERN_META)
        meta["io.modelcontextprotocol/clientCapabilities"] = {"elicitation": {"form": {}}} if elicitation else {}
        params = {"name": name, "arguments": arguments, "_meta": meta}
        if state is not None:
            params["requestState"] = state
        if answer is not None:
            params["inputResponses"] = {"confirm": answer}
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        view = MCPServerStreamableHttpView.as_view(mcp_server=server or self.server)
        response = view(RequestFactory().post(
            "/mcp", body, content_type="application/json", HTTP_ACCEPT="application/json, text/event-stream",
            HTTP_MCP_PROTOCOL_VERSION="2026-07-28", HTTP_MCP_METHOD="tools/call", HTTP_MCP_NAME=name))
        return json.loads(response.content)

    def ask(self, name="refund_order", arguments=None):
        result = self.call(name, arguments or {"order_id": 7})["result"]
        self.assertEqual(result["resultType"], "input_required")
        return result

    def test_asks_first_and_runs_once_after_accept(self):
        asked = self.ask()
        request = asked["inputRequests"]["confirm"]
        self.assertEqual(request["method"], "elicitation/create")
        self.assertEqual(request["params"]["mode"], "form")
        self.assertIn("Run refund_order with these arguments?", request["params"]["message"])
        self.assertIn('"order_id": 7', request["params"]["message"])
        self.assertEqual(request["params"]["requestedSchema"], {"type": "object", "properties": {}})
        self.assertNotIn("django_mcp.confirm", asked["requestState"])  # sealed, not readable
        self.assertEqual(self.runs, [])

        done = self.call("refund_order", {"order_id": 7}, state=asked["requestState"],
                         answer={"action": "accept", "content": {}})["result"]
        self.assertEqual(done["content"][0]["text"], "refunded 7")
        self.assertEqual(self.runs, [7])

    def test_decline_and_cancel_return_a_normal_result_and_do_not_run(self):
        for action in ("decline", "cancel"):
            asked = self.ask()
            result = self.call("refund_order", {"order_id": 7}, state=asked["requestState"],
                               answer={"action": action})["result"]
            self.assertFalse(result["isError"])
            self.assertEqual(result["content"][0]["text"], "The user declined refund_order.")
        self.assertEqual(self.runs, [])

    def test_an_answer_without_our_state_asks_again(self):
        result = self.call("refund_order", {"order_id": 7}, answer={"action": "accept", "content": {}})["result"]
        self.assertEqual(result["resultType"], "input_required")
        self.assertEqual(self.runs, [])

    def test_state_is_bound_to_the_arguments_the_tool_and_its_seal(self):
        state = self.ask()["requestState"]
        accept = {"action": "accept", "content": {}}
        for name, arguments, forged in [("refund_order", {"order_id": 8}, state),
                                        ("annotate", {"note": "x"}, state),
                                        ("refund_order", {"order_id": 7}, state[:-4] + "AAAA")]:
            error = self.call(name, arguments, state=forged, answer=accept)["error"]
            self.assertEqual((error["code"], error["message"]), (-32602, "Invalid or expired requestState"))
        self.assertEqual(self.runs, [])

    def test_another_worker_accepts_the_state(self):
        # Same SECRET_KEY, same server name: a retry can land on any process.
        state = self.ask()["requestState"]
        other = DjangoMCP("ops", stateless=True)
        runs = self.runs

        class RefundTools(MCPToolset):
            mcp_server = other

            @confirm
            def refund_order(self, order_id: int) -> str:
                runs.append(order_id)
                return "refunded"

        other.register_mcptoolset(RefundTools())
        self.call("refund_order", {"order_id": 7}, state=state, answer={"action": "accept", "content": {}}, server=other)
        self.assertEqual(self.runs, [7])

    def test_secret_key_rotation(self):
        from django.test import override_settings
        state = self.ask()["requestState"]
        accept = {"action": "accept", "content": {}}
        new_key = "another-secret-key-of-at-least-thirty-two-chars"
        with override_settings(SECRET_KEY=new_key):
            rotated = DjangoMCP("ops", stateless=True)
        with override_settings(SECRET_KEY=new_key, SECRET_KEY_FALLBACKS=[settings.SECRET_KEY]):
            with_fallback = DjangoMCP("ops", stateless=True)
        for server in (rotated, with_fallback):
            class RefundTools(MCPToolset):
                mcp_server = server

                @confirm
                def refund_order(self, order_id: int) -> str:
                    return "refunded"

            server.register_mcptoolset(RefundTools())
        error = self.call("refund_order", {"order_id": 7}, state=state, answer=accept, server=rotated)["error"]
        self.assertEqual(error["message"], "Invalid or expired requestState")
        result = self.call("refund_order", {"order_id": 7}, state=state, answer=accept, server=with_fallback)["result"]
        self.assertEqual(result["content"][0]["text"], "refunded")

    def test_when_decides_per_call(self):
        small = self.call("refund", {"order_id": 1, "amount": 50})["result"]
        self.assertEqual(small["content"][0]["text"], "refunded")
        self.ask("refund", {"order_id": 2, "amount": 500})
        self.assertEqual(self.runs, [(1, 50.0)])

    def test_refused_without_form_elicitation(self):
        result = self.call("refund_order", {"order_id": 7}, elicitation=False)["result"]
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"],
                         "refund_order needs a client that supports elicitation (MCP 2026-07-28).")
        self.assertEqual(self.runs, [])

    def test_refused_on_2025_protocol(self):
        view = MCPServerStreamableHttpView.as_view(mcp_server=self.server)
        accept = "application/json, text/event-stream"

        def post(body):
            return json.loads(view(RequestFactory().post("/mcp", json.dumps(body), content_type="application/json",
                                                         HTTP_ACCEPT=accept)).content)

        post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {"elicitation": {"form": {}}},
            "clientInfo": {"name": "t", "version": "0"}}})
        result = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "refund_order", "arguments": {"order_id": 7}}})["result"]
        self.assertTrue(result["isError"])
        self.assertIn("needs a client that supports elicitation", result["content"][0]["text"])
        self.assertEqual(self.runs, [])

    def test_arguments_too_long_to_show_are_refused(self):
        result = self.call("annotate", {"note": "x" * 3000})["result"]
        self.assertTrue(result["isError"])
        self.assertIn("too long to show", result["content"][0]["text"])

    def test_stateful_server_is_refused_at_startup(self):
        stateful = DjangoMCP("stateful")

        class StatefulTools(MCPToolset):
            mcp_server = stateful

            @confirm
            def delete_everything(self) -> str:
                return "gone"

        with self.assertRaisesRegex(ImproperlyConfigured, "delete_everything uses @confirm, which needs a stateless"):
            stateful.register_mcptoolset(StatefulTools())


from .mcp import second_mcp


class AltServerDemoTest(TestCase):
    """The sample's /altmcp server serves the bird-census skill and asks before its write tools run."""

    server = second_mcp
    call = ConfirmTest.call
    rpc = SkillsTest.rpc

    def test_serves_the_demo_skill(self):
        listed = self.rpc(self.server, "skills/list")[0]["result"]["skills"]
        self.assertEqual([s["uri"] for s in listed], ["skill://bird-census/SKILL.md"])

    def test_reset_asks_first_and_runs_after_accept(self):
        Bird.objects.create(species="Robin", count=3)
        asked = self.call("reset_species_count", {"name": "Robin"})["result"]
        self.assertEqual(asked["resultType"], "input_required")
        self.assertEqual(Bird.objects.get(species="Robin").count, 3)

        done = self.call("reset_species_count", {"name": "Robin"}, state=asked["requestState"],
                         answer={"action": "accept", "content": {}})["result"]
        self.assertEqual(done["content"][0]["text"], "Reset 1 species matching 'Robin'.")
        self.assertEqual(Bird.objects.get(species="Robin").count, 0)

    def test_small_sighting_runs_without_asking(self):
        result = self.call("record_sighting", {"name": "Robin", "amount": 2})["result"]
        self.assertEqual(result["content"][0]["text"], "Robin: 2")
