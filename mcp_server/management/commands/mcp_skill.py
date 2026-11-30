from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from mcp_server.skills import MAX_NAME_LENGTH, NAME_PATTERN

TEMPLATE = """---
name: {name}
description: Say what this skill is for and when to use it, so the AI client loads it at the right time.
---

# {title}

Steps the client should follow, in order. Name the tools and collections it should use, the
filters it must always apply, and how to present the result.

1. Call `get_server_instructions` first.
2. …

Files next to this one (examples, reference tables) are published with the skill.
"""


class Command(BaseCommand):
    help = "Create <skills dir>/<name>/SKILL.md, a playbook MCP clients load when a task needs it."

    def add_arguments(self, parser):
        parser.add_argument("name", help="lowercase-with-hyphens, e.g. order-report")
        parser.add_argument("--dir", help="The server's skills directory (default: the global server's `skills`)")

    def handle(self, name, dir=None, **options):
        if not NAME_PATTERN.fullmatch(name) or len(name) > MAX_NAME_LENGTH:
            raise CommandError(f"Skill names are lowercase letters, digits and single hyphens "
                               f"(at most {MAX_NAME_LENGTH} characters): {name!r}")
        root = dir or getattr(settings, "DJANGO_MCP_GLOBAL_SERVER_CONFIG", {}).get("skills")
        if root is None:
            raise CommandError("Pass --dir, or set DJANGO_MCP_GLOBAL_SERVER_CONFIG['skills'].")
        root = Path(root)
        manifest = root / name / "SKILL.md"
        if manifest.exists():
            raise CommandError(f"{manifest} already exists.")
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(TEMPLATE.format(name=name, title=name.replace("-", " ").title()))
        # Every file of a skill directory is published, editor backups included.
        gitignore = root / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text("*~\n")
        self.stdout.write(f"Created {manifest}")
        if dir:
            self.stdout.write(f"Publish it with DjangoMCP(..., skills={str(root)!r}).")
