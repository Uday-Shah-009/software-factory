"""Code-hosting integrations (V2 Phase 5). The engine talks to a forge only through this interface; each forge module
uses the host's own authenticated tooling (no credentials are collected or stored by the factory). There is
deliberately no merge operation: merging stays a human action in the forge's own UI."""
import re

class Forge:
    name = "none"
    def available(self):
        """(ok, message): tooling installed and authenticated. Must not print or return credentials."""
        raise NotImplementedError
    def create_pr(self, worktree, base, head, title, body_file, draft=True):
        """Open a pull request from the pushed branch `head` into `base`; returns {number, url}."""
        raise NotImplementedError
    def status(self, worktree, number):
        """Read-only: {number, url, state, draft, review, checks: {passed, failed, pending, total, items: [...]}}."""
        raise NotImplementedError

def detect(remote_url):
    """Forge name from a remote URL, or None."""
    return "github" if re.search(r"(^|[@/.])github\.com[:/]", remote_url or "") else None

def get(name, runner=None):
    if name == "github":
        from .github import GitHub
        return GitHub(runner)
    raise ValueError(f"Unsupported forge: {name}. Supported: github")
