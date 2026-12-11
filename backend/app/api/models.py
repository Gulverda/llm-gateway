from fastapi import APIRouter, Depends, Request

from app.core.auth import require_api_key

router = APIRouter(dependencies=[Depends(require_api_key)])


@router.get("/v1/models")
async def list_models(request: Request) -> dict:
    catalog = request.app.state.catalog
    return {
        "object": "list",
        "data": [
            {
                "id": m.alias,
                "object": "model",
                "created": 0,
                "owned_by": "llm-gateway",
                "description": m.description,
                "routing": m.routing.value,
                "deployments": [d.id for d in m.deployments],
            }
            for m in catalog.aliases()
        ],
    }
