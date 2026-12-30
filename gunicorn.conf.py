"""How the server runs inside Cloud Run."""
import os

import gunicorn

gunicorn.SERVER = "web"  # do not announce the server software
bind = f"0.0.0.0:{os.environ.get('PORT', '8080')}"  # Cloud Run needs all addresses inside the container
workers = 1
threads = 16  # keep equal to "Maximum concurrent requests per instance" on Cloud Run
timeout = 120
control_socket_disable = True  # no admin socket is needed in a container
# /dev/shm is memory inside the container. Only gunicorn's empty heartbeat file goes there.
worker_tmp_dir = "/dev/shm"  # nosec B108
