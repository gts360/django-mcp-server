from pathlib import Path

from django.apps import AppConfig
from django.utils.autoreload import autoreload_started
from django.utils.module_loading import autodiscover_modules


def _watch_skills(sender, **kwargs):
    # A skill file changed after startup is refused until a restart: in development, restart on edits.
    from .djangomcp import skills_dirs
    for directory in skills_dirs:
        sender.watch_dir(Path(directory), "**/*")


class McpServerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "mcp_server"

    def ready(self):
        autodiscover_modules('mcp')
        from .djangomcp import init
        init()
        autoreload_started.connect(_watch_skills)
