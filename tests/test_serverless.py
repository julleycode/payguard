"""Running on Vercel, where a server sleeps between requests and nothing runs in the background."""

import os
import subprocess
import sys

import pytest
from conftest import client_for
from test_wallet import ADMIN, make, node, server  # noqa: F401

import main
import wallet.watch as watch
from api import events, rate_limit, routes

SECRET = "a-long-enough-cron-secret"


@pytest.fixture
def serverless(monkeypatch):
    for module in (main, watch, events, rate_limit, routes):
        monkeypatch.setattr(module, "SERVERLESS", True)
    monkeypatch.setenv("CRON_SECRET", SECRET)


async def cron(server, secret=SECRET):
    return await server.get("/cron", headers={"Authorization": f"Bearer {secret}"})


async def test_schedule_needs_its_secret(serverless, server, monkeypatch):
    assert (await cron(server, "wrong")).status_code == 401
    assert (await server.get("/cron")).status_code == 401
    monkeypatch.delenv("CRON_SECRET")
    assert (await cron(server, "")).status_code == 401


async def test_schedule_does_the_background_checks(serverless, server, node, make):
    async def watcher():
        return (await server.get("/dashboard/status", headers=ADMIN)).json()["watcher"]

    assert (await watcher())["running"] is False
    assert (await cron(server)).json()["error"] is None
    # What another server would answer: from the database, not from its own memory
    watch.state.update(running=False, last_success=None, error="stale")
    seen = await watcher()
    assert seen["running"] and seen["last_success"] and seen["error"] is None


async def test_stream_tells_the_browser_to_stop(serverless, server):
    assert (await server.get("/dashboard/stream", headers=ADMIN)).status_code == 204


async def test_rate_limit_counts_the_real_client(serverless, chain, monkeypatch):
    monkeypatch.setattr(main, "RATE_LIMIT_PER_MINUTE", 2)
    async with client_for(main.create_app()) as client:
        def ask(ip):
            return client.get("/", headers={"X-Forwarded-For": ip})

        assert [(await ask("1.1.1.1")).status_code for _ in range(3)] == [200, 200, 429]
        assert (await ask("2.2.2.2")).status_code == 200


@pytest.mark.parametrize(
    "url, ssl",
    [
        ("postgres://u:p%40@h/db?sslmode=require&supa=base-pooler.x", "require"),
        ("postgresql://u:p%40@h/db?channel_binding=require&sslmode=require", "require"),
        ("postgresql://u:p%40@h/db", None),
    ],
)
def test_provider_database_urls(url, ssl):
    code = "import db.database as d; print(d.DATABASE_URL, d.connect_args.get('ssl'))"
    env = {**os.environ, "DATABASE_URL": "", "POSTGRES_URL": url}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert out.stdout.strip() == f"postgresql+asyncpg://u:p%40@h/db {ssl}", out.stderr


def test_refuses_to_lose_the_books(serverless, monkeypatch):
    monkeypatch.setattr(main, "IS_POSTGRES", False)
    with pytest.raises(RuntimeError, match="PostgreSQL"):
        main.check_config()
