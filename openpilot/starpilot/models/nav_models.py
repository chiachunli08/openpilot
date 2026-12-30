"""Navigation-aware models have additional image and maneuver inputs."""
NAV_INFO = {
  'n16-nav': "N16 with a route map and the next maneuver as additional inputs.",
  'hairpin': "N16 Nav with updated gas and brake predictions for turns. It uses the original N16 steering model.",
}
PARAM = 'NavModelInputs'
NAV_RECOMMENDED = 'hairpin'
NAV_LOCKED = "Enable Experimental Navigation in Vehicle Settings before selecting this model"


def navigation_model(row: dict) -> bool:
  mid = row["id"]
  return row.get("uses_external_gpu") is True and (row.get("nav_aware") is True or mid in NAV_INFO or mid.endswith("-nav"))


def nav_models_enabled() -> bool:
  try:
    from openpilot.common.params import Params
    from openpilot.starpilot.navigation.nav_model_feed import enabled
    return enabled(Params())
  except (ImportError, OSError, RuntimeError):
    return False
