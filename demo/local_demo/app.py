"""The chat API with the scripted receptionist, plus the routes that show the other side of a booking."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel, Field

from chat_api.app import Services, create_app
from chat_api.logs import configure_logging
from chat_api.settings import Settings
from chat_api.state import MemoryState

from .receptionist import ScriptedReceptionist
from .world import MAX_SKIP_MINUTES, World

SITE = Path(__file__).parents[2] / "web" / "site" / "dist"


class TechnicianReply(BaseModel):
    technician_id: Annotated[str, Field(max_length=40)]
    body: Annotated[str, Field(min_length=1, max_length=160)]


class Skip(BaseModel):
    minutes: Annotated[int, Field(ge=1, le=MAX_SKIP_MINUTES)]


def demo_routes(world: World) -> APIRouter:
    router = APIRouter(prefix="/api/demo", tags=["demo"])

    @router.get("/state")
    async def state() -> dict[str, Any]:
        return world.snapshot()

    @router.post("/technician-reply")
    async def technician_reply(reply: TechnicianReply) -> dict[str, Any]:
        try:
            world.technician_replies(reply.technician_id, reply.body)
        except KeyError as exc:
            raise HTTPException(404, "Unknown technician.") from exc
        return world.snapshot()

    @router.post("/skip")
    async def skip(request: Skip) -> dict[str, Any]:
        world.skip(request.minutes)
        return world.snapshot()

    @router.post("/reset")
    async def reset() -> dict[str, Any]:
        world.reset()
        return world.snapshot()

    return router


def create(world: World | None = None, word_delay: float = 0.03) -> FastAPI:
    configure_logging()
    world = world or World()
    settings = Settings(environment="local", agent="fake", rate_limit_messages=200, allowed_origins="")
    if SITE.is_dir():
        settings = settings.model_copy(update={"test_client_dir": str(SITE)})
    services = Services(agent=ScriptedReceptionist(world, word_delay), state=MemoryState(), today=world.today)
    return create_app(settings, services, extra_routes=demo_routes(world))
