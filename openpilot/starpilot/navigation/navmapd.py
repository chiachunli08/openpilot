"""Renders the route map and next maneuver that navigation-aware driving models take as inputs."""
import os
import sqlite3
import time
from contextlib import closing, suppress

if __name__ == '__main__':
  for key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[key] = '1'

import numpy as np

from openpilot.selfdrive.navigation.renderer import MapRenderer
from openpilot.selfdrive.navigation.route import RouteTracker, local_meters, nearest_segment
from openpilot.starpilot.gps.source import GPS_SERVICES
from openpilot.starpilot.navigation import nav_model_feed as feed
from openpilot.starpilot.navigation.nav_maps import open_maps
from openpilot.starpilot.navigation.runtime import location
from openpilot.starpilot.navigation.wire import navigation_state

RATE_HZ = 10.  # a map takes about 60 ms to draw on a comma four
OFF_ROUTE_M = 30.  # a fix this far from the line is not on the route the map would show


class MapFeed:
  def __init__(self, renderer, command: bool = True):
    self.renderer = renderer
    self.command = command
    self.tracker = None
    self.route = None
    self.nav = None

  def update_route(self, nav):
    if nav is not None and nav is self.nav:
      return
    self.nav = nav
    guiding = nav is not None and nav.enabled and nav.status == 'guiding'
    route = [(p.longitude, p.latitude) for p in nav.route] if guiding else []
    if route != self.route:
      self.route = route
      self.tracker = RouteTracker(np.asarray(route)) if len(route) >= 2 else None

  def picture(self, fix, now_ns: int) -> np.ndarray | None:
    if self.tracker is None or fix is None:
      return None
    stamp, gps, speed, _ = fix
    if speed is None or not 0 <= now_ns - stamp <= feed.NAV_AGE_NS:
      return None
    tracker = self.tracker
    point = local_meters(gps, tracker.route[0])
    if nearest_segment(tracker.path[:-1], tracker.path[1:], point)[2] > OFF_ROUTE_M:
      return None
    # As in training, the map sits on the route and heads along it, moved ahead by the distance driven since the fix.
    progress = tracker.project(*gps) + speed * (now_ns - stamp) * 1e-9
    image, valid = self.renderer.render(*tracker.pose(progress), tracker.route)
    return image if valid else None

  def packet(self, nav, fix, now_ns: int) -> bytes:
    self.update_route(nav)
    if self.tracker is None or not nav.controlValid or fix is None or fix[2] is None:
      return feed.encode(now_ns, None, None)
    vector = feed.maneuver_vector(nav, fix[2], now_ns)
    if vector is None:
      return feed.encode(now_ns, None, None)
    return feed.encode(now_ns, self.picture(fix, now_ns), vector if self.command else None)


def main():
  from openpilot.cereal import messaging
  from openpilot.common.realtime import Ratekeeper, drop_realtime, set_core_affinity
  from openpilot.common.swaglog import cloudlog
  from openpilot.starpilot.models.manager import catalog
  from openpilot.starpilot.models.receipt import read_pair_receipt, read_receipt
  from openpilot.starpilot.models.nav_models import navigation_model

  with suppress(OSError):
    drop_realtime()
    os.nice(10)
    set_core_affinity([0, 1, 2])

  # Model randomization and startup fallback can change the saved choice.
  entries = catalog()
  while True:
    pair = read_pair_receipt()
    load = read_receipt()
    candidates = (pair.lateral_id, pair.longitudinal_id) if pair else ()
    if load is not None:
      candidates += (load.model_id,)
    if any(mid in entries and navigation_model(entries[mid]) for mid in candidates):
      archive = open_maps()
      if archive is not None:
        break
    time.sleep(2)

  with closing(archive):
    maps = MapFeed(MapRenderer(archive))
    sock = messaging.pub_sock(feed.ENDPOINT)
    sm = messaging.SubMaster(list(GPS_SERVICES))
    rate = Ratekeeper(RATE_HZ, print_delay_threshold=None)
    nav = None
    while True:
      sm.update(0)
      now_ns = time.monotonic_ns()
      if sm.updated['starpilotNavigation']:
        nav = navigation_state(sm['starpilotNavigation'])
      try:
        if nav is not None and sm.valid['starpilotNavigation'] and sm.alive['starpilotNavigation']:
          packet = maps.packet(nav, location(sm, now_ns), now_ns)
        else:
          maps.update_route(None)
          packet = feed.encode(now_ns, None, None)
      except (AttributeError, IndexError, TypeError, ValueError, OSError, sqlite3.Error):
        cloudlog.exception("Cannot prepare navigation model inputs")
        packet = feed.encode(now_ns, None, None)
      sock.send(packet)
      rate.keep_time()


if __name__ == '__main__':
  main()
