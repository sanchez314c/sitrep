"""Test configuration: socket blocker, fixtures, FakeLLM, FakeClock."""
from __future__ import annotations

import asyncio
import socket
import tempfile
from pathlib import Path
from typing import AsyncIterator

import pytest
import pytest_asyncio

from sitrep.clock import FakeClock
from sitrep.config import Config
from sitrep.db import Database
from sitrep.llm import FakeLLM


# --- Block all real network ---

_original_connect = socket.socket.connect


@pytest.fixture(autouse=True)
def _block_network(monkeypatch):
    """Autouse fixture: block all socket connections to prevent real network."""
    def _blocked_connect(self, *args, **kwargs):
        raise OSError("Network access blocked in tests")
    monkeypatch.setattr(socket.socket, "connect", _blocked_connect)
    yield


# --- Fixtures ---

@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock(start=1_700_000_000.0)


@pytest.fixture
def tmp_data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    return d


@pytest.fixture
def config(tmp_data_dir: Path) -> Config:
    return Config(
        data_dir=tmp_data_dir,
        llm_api_key="test-key",
        x_bearer_token="test-x-token",
        disable_network_tasks=True,
    )


@pytest.fixture
def db(config: Config, fake_clock: FakeClock) -> Database:
    database = Database(config.db_path, fake_clock)
    database.init_sync()
    yield database
    database.close()


@pytest.fixture
def fake_llm() -> FakeLLM:
    return FakeLLM()


# --- pytest-asyncio config ---

@pytest.fixture
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()
