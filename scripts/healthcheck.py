#!/opt/python_server/.venv/bin/python3
import http.client
import os


def main():
    connection = http.client.HTTPConnection("127.0.0.1", int(os.getenv("PORT", "8080")), timeout=4)
    try:
        connection.request("GET", "/ready")
        return 0 if connection.getresponse().status == 200 else 1
    except (OSError, http.client.HTTPException):
        return 1
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
