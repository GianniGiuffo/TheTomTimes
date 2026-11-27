"""Build a Hugo release and activate it for the running web server."""

import argparse
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.main import SITE_DIR


WEB_ROOT = Path("/var/lib/thetomtimes")


def render_site(site_dir, web_root):
    web_root.mkdir(parents=True, exist_ok=True)
    current = web_root / "current"
    previous = current.readlink() if current.is_symlink() else None
    with TemporaryDirectory(prefix=".hugo-", dir=web_root) as temporary:
        staging = Path(temporary)
        destination = staging / "public"
        subprocess.run(
            ["hugo", "--source", str(site_dir), "--minify", "--panicOnWarning", "--noBuildLock",
             "--destination", str(destination)],
            check=True,
        )
        if not (destination / "index.html").is_file():
            raise ValueError("La build Hugo non contiene la homepage")
        release = web_root / staging.name.replace(".hugo-", "release-", 1)
        link = staging / "next"
        link.symlink_to(release.name, target_is_directory=True)
        destination.replace(release)
        link.replace(current)

    for obsolete in web_root.glob("release-*"):
        if (re.fullmatch(r"release-[a-z0-9_]{8}", obsolete.name)
                and obsolete != release and obsolete.name != str(previous) and not obsolete.is_symlink()):
            shutil.rmtree(obsolete, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="Genera il sito servito da Nginx.")
    parser.add_argument("--site", type=Path, default=SITE_DIR)
    parser.add_argument("--web-root", type=Path, default=WEB_ROOT)
    args = parser.parse_args()
    try:
        render_site(args.site.resolve(), args.web_root.resolve())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Errore: {error}\n")


if __name__ == "__main__":
    main()
