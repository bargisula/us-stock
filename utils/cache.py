import time

# --- Cache Setup ---
class SimpleCache:
    def __init__(self, default_ttl=300):
        self.cache = {}
        self.default_ttl = default_ttl

    def get(self, key):
        if key in self.cache:
            data, expiry = self.cache[key]
            if time.time() < expiry:
                return data
            else:
                del self.cache[key]
        return None

    def set(self, key, data, ttl=None):
        ttl = ttl or self.default_ttl
        self.cache[key] = (data, time.time() + ttl)

market_cache = SimpleCache(default_ttl=300) 
stock_cache = SimpleCache(default_ttl=120)  
macro_cache = SimpleCache(default_ttl=7200)
