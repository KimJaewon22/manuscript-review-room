"""Switch off every Codex capability this app does not use.

The review sends text in and takes text out; it never needs the model to run
commands, browse, search the web, call connectors/plugins or spawn agents.
A manuscript can contain text that tries to make the model do exactly that
(prompt injection), so those tools are removed rather than relying only on
the read-only sandbox. Measured on codex-cli 0.172: with the previous flags the
model still had a shell tool and tried to run a command (the sandbox refused it);
with the features below disabled it reports that it has no tools.

Feature names differ between Codex versions and an unknown name makes
`codex exec` exit with "Unknown feature flag". So the names are read from the
installed CLI (`codex features list`) once per process and only features that
exist and are enabled are disabled.
"""

import logging
import re
import subprocess
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# Capabilities that let the model act or reach outside the prompt.
TOOL_FEATURES = frozenset({
    "apps", "browser_use", "browser_use_external", "browser_use_full_cdp_access",
    "computer_use", "hooks", "image_generation", "in_app_browser", "multi_agent",
    "plugins", "remote_plugin", "shell_tool", "skill_search",
    "skill_mcp_dependency_install", "unified_exec",
})
# Names added by later versions that follow the same families.
TOOL_PATTERN = re.compile(
    r"^(browser_.*|.*_browser|computer_use.*|plugin.*|remote_plugin.*|web_search.*|"
    r"connectors?.*|.*_connector|apps_.*)$")

# Web search is a config value, not a feature flag; unknown config keys are ignored.
BASE_ARGS = ["-c", 'web_search="disabled"']

_cache: Dict[str, List[str]] = {}


def features_to_disable(listing: str) -> List[str]:
    """Names of enabled tool features in `codex features list` output.

    Each line is `name  stage  true|false`; stage may contain spaces
    ("under development"), so only the first and last tokens are used.
    """
    names = []
    for line in (listing or "").splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[-1].lower() != "true":
            continue
        name = parts[0]
        if name in TOOL_FEATURES or TOOL_PATTERN.match(name):
            names.append(name)
    return sorted(set(names))


def features_list(executable: str, run=None) -> str:
    """Raw `codex features list` text, or '' when the CLI cannot print it."""
    run = run or subprocess.run
    try:
        result = run([executable, "features", "list"], capture_output=True, text=True,
                     encoding="utf-8", errors="replace", timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if getattr(result, "returncode", 1) != 0:
        return ""
    return result.stdout or ""


def isolation_args(executable: str, lister=None) -> List[str]:
    """Extra `codex exec` arguments that remove the tool features."""
    key = str(executable)
    if key not in _cache:
        listing = (lister or features_list)(executable)
        disabled = features_to_disable(listing)
        if not disabled:
            # Older Codex without `features list`, or nothing to turn off. The
            # read-only sandbox, empty working directory and ephemeral session
            # still apply.
            logger.warning("Codex tool features could not be listed; relying on the sandbox.")
        _cache[key] = [arg for name in disabled for arg in ("--disable", name)]
    return BASE_ARGS + _cache[key]


def reset_cache() -> None:
    _cache.clear()
