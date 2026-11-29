import os

from dashboard import app, start_dashboard

if os.getenv("WEBSITE_INSTANCE_ID") and not os.getenv("PROSPER_DASHBOARD_PASSWORD"):
    raise RuntimeError("Set PROSPER_DASHBOARD_PASSWORD before starting the dashboard on Azure.")

start_dashboard()
