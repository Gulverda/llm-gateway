from fastapi import APIRouter, Request

router = APIRouter()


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
                "deployments": [d.id for d in m.deployments],
            }
            for m in catalog.aliases()
        ],
    }
