from fastapi import APIRouter

from api.controllers import market_controller as controller
from api.middlewares.rate_limit import authenticated_rate_limit, mutation_rate_limit


router = APIRouter(tags=["Marché et analyse"], dependencies=[authenticated_rate_limit])

router.add_api_route("/market", controller.overview, methods=["GET"])
router.add_api_route("/market/board", controller.board, methods=["GET"])
router.add_api_route("/market/refresh", controller.refresh_quotes, methods=["POST"], dependencies=[mutation_rate_limit])
router.add_api_route("/structures", controller.structures, methods=["GET"])
router.add_api_route("/structures/{symbol}/analysis", controller.analysis, methods=["GET"])
router.add_api_route("/structures/{symbol}/assistant", controller.assistant, methods=["POST"])
router.add_api_route("/structures/{symbol}/assistant/stream", controller.assistant_stream, methods=["POST"])
router.add_api_route("/assistant/stream", controller.general_assistant_stream, methods=["POST"])
