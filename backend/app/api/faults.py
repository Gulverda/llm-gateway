from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, model_validator

from app.core.auth import require_admin
from app.core.errors import GatewayError
from app.routing.faults import Fault, FaultRegistry
from app.routing.prices import sync_prices

router = APIRouter(prefix="/admin/faults", tags=["admin"], dependencies=[Depends(require_admin)])


class FaultIn(BaseModel):
    status: int | None = Field(default=None, ge=400, le=599)
    timeout: bool = False
    remaining: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _one_kind(self) -> "FaultIn":
        if not self.timeout and self.status is None:
            raise ValueError("set either status (e.g. 503) or timeout: true")
        return self


def _registry(request: Request) -> FaultRegistry:
    return request.app.state.router.faults


Registry = Annotated[FaultRegistry, Depends(_registry)]


@router.get("")
async def list_faults(registry: Registry) -> dict:
    return {"data": [f.as_dict() for f in registry.list()]}


@router.put("/{deployment_id}")
async def set_fault(deployment_id: str, body: FaultIn, request: Request,
                    registry: Registry) -> dict:
    if deployment_id not in request.app.state.catalog.deployment_ids():
        raise GatewayError(404, f"Unknown deployment '{deployment_id}'.",
                           code="deployment_not_found")
    fault = registry.set(Fault(deployment_id=deployment_id, status=body.status,
                               timeout=body.timeout, remaining=body.remaining))
    return fault.as_dict()


@router.delete("/{deployment_id}")
async def clear_fault(deployment_id: str, registry: Registry) -> dict:
    return {"deployment_id": deployment_id, "cleared": registry.clear(deployment_id)}


@router.delete("")
async def clear_all(registry: Registry) -> dict:
    registry.clear_all()
    return {"cleared": True}


catalog_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@catalog_router.get("/catalog")
async def catalog(request: Request, registry: Registry) -> dict:
    """Aliases with their deployments, prices and any injected fault (for the console)."""
    faults = {f.deployment_id: f.as_dict() for f in registry.list()}
    gateway = request.app.state.router
    return {"data": [
        {"alias": m.alias, "description": m.description, "routing": m.routing.value,
         "deployments": [
            {**d.model_dump(mode="json"), "fault": faults.get(d.id),
             "circuit": gateway.breaker.snapshot(d.id),
             "latency": gateway.latency.snapshot(d.id)} for d in m.deployments
        ]}
        for m in request.app.state.catalog.aliases()
    ]}


@catalog_router.post("/catalog/sync-prices")
async def sync_catalog_prices(request: Request) -> dict:
    """Reload deployment prices from KodikRouter's public catalog (GET /v1/catalog/models)."""
    report = await sync_prices(request.app.state.catalog, request.app.state.http,
                               request.app.state.settings.kodikrouter_base_url)
    return {"data": report}
