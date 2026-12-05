"""The whole app must import and build every MCP server (a skill whose id prefix is not an agent used to crash start-up)."""


def test_app_builds_all_mcp_servers():
    import app.skills.load_all  # noqa: F401
    from app.harness import core
    from app.mcp import servers
    built = servers.build()
    assert set(built) >= {"auditor", "tracker", "scout", "conductor", "receiver"}
    assert "records.link" in core.REGISTRY and "docs.understand" in core.REGISTRY
    import app.main  # noqa: F401  imports routes, loops and mounts the servers
