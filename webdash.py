#!/usr/bin/env python3
"""Old name of the dashboard, kept only so a dashboard service set up before the files moved into folders still
starts. The dashboard is now dashboard/server.py. Re-run the service setup once and this file is not needed:
    cd ~/fbs-upload && sudo sh setup/dashboard_service.sh
"""
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.argv[0] = os.path.join(HERE, "dashboard", "server.py")
sys.path[0] = HERE
runpy.run_path(sys.argv[0], run_name="__main__")
