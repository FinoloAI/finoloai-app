from slowapi import Limiter
from slowapi.util import get_remote_address

from .config import get_settings

# In-memory by default. With several API replicas, point storage_uri at Redis
# (e.g. Limiter(..., storage_uri="redis://redis:6379")) so limits are shared.
limiter = Limiter(key_func=get_remote_address, enabled=get_settings().environment != "test")
