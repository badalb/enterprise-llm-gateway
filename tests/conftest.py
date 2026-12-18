import os
from secrets import token_urlsafe

# Generated only in the pytest process, before application imports.
for tenant in ("ENGINEERING", "CUSTOMER_SUPPORT", "ANALYTICS"):
    os.environ[f"GATEWAY_{tenant}_KEY"] = token_urlsafe(32)
