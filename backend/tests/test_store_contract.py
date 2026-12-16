"""One behaviour contract for both stores: MemoryStore (used by every unit test) and TableStore.

MemoryStore re-implements a small part of Azure Table Storage by hand, so it can drift from the
real service. These tests run the same assertions against both. TableStore runs against Azurite,
the storage emulator, when AZURITE_CONNECTION_STRING is set (CI starts Azurite as a service
container); otherwise those cases are skipped and only MemoryStore runs.

    docker run -p 10002:10002 mcr.microsoft.com/azure-storage/azurite azurite-table --tableHost 0.0.0.0
    AZURITE_CONNECTION_STRING="UseDevelopmentStorage=true" uv run pytest -m integration
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest
from azure.core.exceptions import ResourceNotFoundError

from receptionist.store import ConcurrencyConflict, MemoryStore, Store, TableStore, claim_idempotency

AZURITE = os.environ.get("AZURITE_CONNECTION_STRING", "")


@pytest.fixture(
    params=[
        "memory",
        pytest.param(
            "table",
            marks=[
                pytest.mark.integration,
                pytest.mark.skipif(not AZURITE, reason="AZURITE_CONNECTION_STRING is not set"),
            ],
        ),
    ]
)
def store(request: pytest.FixtureRequest) -> Iterator[Store]:
    if request.param == "memory":
        yield MemoryStore()
        return
    from azure.data.tables import TableServiceClient

    yield TableStore(TableServiceClient.from_connection_string(AZURITE))


@pytest.fixture
def pk() -> str:
    """A fresh partition per test, so runs against a shared Azurite never see each other's rows."""
    return f"t{uuid.uuid4().hex[:12]}"


def test_insert_then_get_round_trips_json_fields(store: Store, pk: str) -> None:
    entity = {
        "PartitionKey": pk,
        "RowKey": "tech_1",
        "name": "John",
        "skills": ["general_plumbing", "water_heaters"],
        "weekly_schedule": {"mon": [["08:00", "16:00"]]},
        "active": True,
        "attempts": 2,
    }
    store.insert("Technicians", entity)
    row = store.get("Technicians", pk, "tech_1")
    assert row is not None
    assert row["skills"] == ["general_plumbing", "water_heaters"]
    assert row["weekly_schedule"] == {"mon": [["08:00", "16:00"]]}
    assert row["active"] is True
    assert row["attempts"] == 2
    assert row["etag"]


def test_get_missing_returns_none(store: Store, pk: str) -> None:
    assert store.get("Technicians", pk, "nobody") is None


def test_insert_duplicate_raises_conflict(store: Store, pk: str) -> None:
    store.insert("ServiceRequests", {"PartitionKey": pk, "RowKey": "req_1", "status": "new"})
    with pytest.raises(ConcurrencyConflict):
        store.insert("ServiceRequests", {"PartitionKey": pk, "RowKey": "req_1", "status": "new"})


def test_update_with_current_etag_succeeds_and_changes_etag(store: Store, pk: str) -> None:
    first = store.insert("ServiceRequests", {"PartitionKey": pk, "RowKey": "req_1", "status": "new"})
    updated = store.update("ServiceRequests", {**first, "status": "matching"}, etag=first["etag"])
    assert updated["status"] == "matching"
    assert updated["etag"] != first["etag"]


def test_update_with_stale_etag_raises_conflict(store: Store, pk: str) -> None:
    """The optimistic lock that stops two confirmations booking the same slot."""
    first = store.insert("ServiceRequests", {"PartitionKey": pk, "RowKey": "req_1", "status": "new"})
    store.update("ServiceRequests", {**first, "status": "matching"}, etag=first["etag"])
    with pytest.raises(ConcurrencyConflict):
        store.update("ServiceRequests", {**first, "status": "failed"}, etag=first["etag"])


def test_update_missing_entity_raises_not_found(store: Store, pk: str) -> None:
    with pytest.raises(ResourceNotFoundError):
        store.update("ServiceRequests", {"PartitionKey": pk, "RowKey": "ghost", "status": "new"})


def test_update_replaces_the_whole_entity(store: Store, pk: str) -> None:
    first = store.insert("ServiceRequests", {"PartitionKey": pk, "RowKey": "req_1", "status": "new", "note": "x"})
    store.update("ServiceRequests", {"PartitionKey": pk, "RowKey": "req_1", "status": "matching"}, etag=first["etag"])
    row = store.get("ServiceRequests", pk, "req_1")
    assert row is not None
    assert "note" not in row


def test_upsert_creates_then_overwrites(store: Store, pk: str) -> None:
    store.upsert("Skills", {"PartitionKey": pk, "RowKey": "drain_services", "name": "Drains"})
    store.upsert("Skills", {"PartitionKey": pk, "RowKey": "drain_services", "name": "Drain services"})
    row = store.get("Skills", pk, "drain_services")
    assert row is not None
    assert row["name"] == "Drain services"


def test_query_filters_with_eq_and_range(store: Store, pk: str) -> None:
    for rk, status, created in [
        ("req_1", "awaiting_technician", "2026-01-01T10:00:00Z"),
        ("req_2", "awaiting_technician", "2026-01-02T10:00:00Z"),
        ("req_3", "confirmed", "2026-01-03T10:00:00Z"),
    ]:
        store.insert("ServiceRequests", {"PartitionKey": pk, "RowKey": rk, "status": status, "created_at": created})

    waiting = store.query("ServiceRequests", f"PartitionKey eq '{pk}' and status eq 'awaiting_technician'")
    assert sorted(r["RowKey"] for r in waiting) == ["req_1", "req_2"]

    recent = store.query("ServiceRequests", f"PartitionKey eq '{pk}' and created_at ge '2026-01-02T00:00:00Z'")
    assert sorted(r["RowKey"] for r in recent) == ["req_2", "req_3"]

    not_confirmed = store.query("ServiceRequests", f"PartitionKey eq '{pk}' and status ne 'confirmed'")
    assert len(not_confirmed) == 2


def test_query_limit(store: Store, pk: str) -> None:
    for i in range(3):
        store.insert("RequestEvents", {"PartitionKey": pk, "RowKey": f"ev{i}", "kind": "x"})
    assert len(store.query("RequestEvents", f"PartitionKey eq '{pk}'", limit=1)) == 1


def test_query_on_boolean_field(store: Store, pk: str) -> None:
    store.insert("Technicians", {"PartitionKey": pk, "RowKey": "a", "active": True})
    store.insert("Technicians", {"PartitionKey": pk, "RowKey": "b", "active": False})
    rows = store.query("Technicians", f"PartitionKey eq '{pk}' and active eq true")
    assert [r["RowKey"] for r in rows] == ["a"]


def test_delete_is_idempotent_for_present_rows(store: Store, pk: str) -> None:
    store.insert("Bookings", {"PartitionKey": pk, "RowKey": "bk_1", "graph_event_id": "evt"})
    store.delete("Bookings", pk, "bk_1")
    assert store.get("Bookings", pk, "bk_1") is None


def test_claim_idempotency_only_once(store: Store) -> None:
    key = uuid.uuid4().hex
    assert claim_idempotency(store, key, scope="contract") is True
    assert claim_idempotency(store, key, scope="contract") is False
