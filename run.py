#!/usr/bin/env python3
import argparse
import os
import socket
import webbrowser
from pathlib import Path


def lan_ip():
    connection = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        connection.connect(("8.8.8.8", 80))
        return connection.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description="Run the local pharmacy ERP.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-demo", action="store_true", help="Do not seed demo records on a new database.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser window.")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent
    data = root / "data"
    data.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "mederp.settings")
    os.environ.setdefault("MEDERP_DATA_DIR", str(data))

    secret_key = data / "secret_key.txt"
    if not secret_key.exists():
        from django.core.management.utils import get_random_secret_key

        secret_key.write_text(get_random_secret_key(), encoding="utf-8")
        try:
            secret_key.chmod(0o600)
        except OSError:
            pass

    database = data / "mederp.sqlite3"
    fresh_database = not database.exists() or database.stat().st_size == 0

    import django

    django.setup()
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from waitress import create_server

    call_command("migrate", interactive=False, verbosity=1)
    User = get_user_model()
    if not User.objects.exists():
        administrator = User.objects.create_superuser(
            "admin", "admin@localhost", "admin123"
        )
        from pharmacy.models import get_profile

        profile = get_profile(administrator)
        profile.must_change_password = True
        profile.save(update_fields=["must_change_password"])
        print("Created local administrator: admin / admin123")
        print("Change this password immediately after the first login.")

    call_command("collectstatic", interactive=False, verbosity=0)
    if fresh_database and not args.no_demo:
        call_command("seed_demo", verbosity=1)

    local_url = f"http://localhost:{args.port}"
    network_url = f"http://{lan_ip()}:{args.port}"
    print(f"Local: {local_url}", flush=True)
    print(f"LAN:   {network_url}", flush=True)
    from mederp.wsgi import application

    server = create_server(application, host="0.0.0.0", port=args.port, threads=8)
    if not args.no_browser:
        webbrowser.open(local_url)
    server.run()


if __name__ == "__main__":
    main()
