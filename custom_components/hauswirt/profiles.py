"""The bound product IDs that the vendor app routes to a device page."""

from .bread import PROFILES as BREAD_PROFILES
from .coffee import PROFILES as COFFEE_PROFILES
from .device import Profile
from .i7 import PROFILE as I7
from .i9 import PROFILE as I9

PROFILES: dict[int, Profile] = {5: I7, 6: I9, **BREAD_PROFILES, **COFFEE_PROFILES}
