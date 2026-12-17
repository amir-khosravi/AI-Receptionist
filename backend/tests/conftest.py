"""Fixtures for the unit tests. Everything runs in memory: no Azure, no real SMS."""

import os

import pytest

os.environ.setdefault("GRAPH_CLIENT_ID", "00000000-0000-0000-0000-000000000000")
os.environ["SMS_WEBHOOK_SECRET"] = "test-secret"

from support import Clock, FakeGraph

from receptionist.sms import MockSmsProvider
from receptionist.store import MemoryStore
from receptionist.workflow import Queue, Workflow


@pytest.fixture
def wf():
    clock = Clock()
    workflow = Workflow(MemoryStore(), FakeGraph(), MockSmsProvider(webhook_secret="test-secret"), Queue(), clock=clock)
    workflow.clock_obj = clock
    return workflow
