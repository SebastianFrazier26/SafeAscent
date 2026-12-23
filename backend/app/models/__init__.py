"""
Database models export.
Import all models here to make them available for Alembic migrations.
"""
from app.models import catalog  # noqa: F401  (MP route catalog, 0008)
from app.models import conditions  # noqa: F401  (Phase 2a daily conditions and normals)
from app.models import exposure  # noqa: F401  (exposure index, 0011)
from app.models import features  # noqa: F401  (MP similarity features, 0009)
from app.models import legacy  # noqa: F401  (registers FK targets on Base.metadata)
from app.models import links  # noqa: F401  (R10 accident route links, 0010)
from app.models import model_registry  # noqa: F401  (Phase 3, 0012)
from app.models import pipeline  # noqa: F401  (Phase 2 bookkeeping tables)
from app.models import reference  # noqa: F401  (Phase 2a reference and review tables)
from app.models import weather_archive  # noqa: F401  (weather archive, 0021)
from app.models.accident import Accident
from app.models.mp_location import MpLocation
from app.models.mp_route import MpRoute

__all__ = [
    "Accident",
    "MpLocation",
    "MpRoute",
]
