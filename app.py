import os

from dashboard import AUTH, app, start_dashboard

if os.getenv("WEBSITE_INSTANCE_ID") and not AUTH.path.exists() and not (
        os.getenv("PROSPER_ADMIN_PASSWORD") or os.getenv("PROSPER_DASHBOARD_PASSWORD")):
    raise RuntimeError("Set PROSPER_ADMIN_PASSWORD before starting the dashboard on Azure.")

start_dashboard()
