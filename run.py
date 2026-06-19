"""Launch the georeferencing tool. Run:  python run.py
Then open http://127.0.0.1:5000 in a browser.
"""
import os
import sys
import webbrowser
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "backend"))

from app import app  # noqa: E402

if __name__ == "__main__":
    url = "http://127.0.0.1:5000"
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    print("Georef tool:", url)
    app.run(host="127.0.0.1", port=5000, threaded=True)
