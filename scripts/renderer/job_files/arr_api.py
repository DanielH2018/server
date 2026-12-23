"""The port and API version of each *arr app, for the notification seed Job and `probe.py arr`.

Both reach the API at the Service ClusterIP, not through Traefik: no app has an Authelia bypass
for `/api/*`, so a routed request redirects to the login page instead of reaching the app.
"""

ARR_PORTS = {"sonarr": 8989, "radarr": 7878, "lidarr": 8686, "prowlarr": 9696}
ARR_API_VERSIONS = {"sonarr": "v3", "radarr": "v3", "lidarr": "v1", "prowlarr": "v1"}
