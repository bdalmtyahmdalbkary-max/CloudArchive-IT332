"""WSGI entry point used by Gunicorn and by ``python run.py``."""

from app import create_app
from app.config import Config

app = create_app(Config)

if __name__ == "__main__":
    # Development only: the container runs Gunicorn with one worker and threads.
    app.run(host="0.0.0.0", port=Config.NODE_PORT, threaded=True, debug=False)