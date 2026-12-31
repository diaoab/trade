from fastapi import APIRouter

from api.controllers import portfolio_controller as controller
from api.middlewares.rate_limit import authenticated_rate_limit


router = APIRouter(tags=["Portefeuille"], dependencies=[authenticated_rate_limit])

router.add_api_route("/portfolio", controller.get_portfolio, methods=["GET"])
router.add_api_route("/portfolio/positions", controller.add_position, methods=["POST"], status_code=201)
router.add_api_route("/portfolio/positions/{position_id}", controller.delete_position, methods=["DELETE"])
router.add_api_route("/portfolio/positions/{position_id}/sale", controller.sell_position, methods=["POST"], status_code=201)
router.add_api_route("/portfolio/sales/{sale_id}", controller.cancel_sale, methods=["DELETE"])
router.add_api_route("/portfolio/cash", controller.add_cash, methods=["POST"], status_code=201)
router.add_api_route("/portfolio/cash/{movement_id}", controller.delete_cash, methods=["DELETE"])

router.add_api_route("/portfolios", controller.create_portfolio, methods=["POST"], status_code=201)
router.add_api_route("/portfolios/{portfolio_id}", controller.update_portfolio, methods=["PATCH"])
router.add_api_route("/portfolios/{portfolio_id}", controller.delete_portfolio, methods=["DELETE"])
