import argparse
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

ROLES = {
    "migrator": "database_password",
    "app_api": "password_app_api",
    "app_worker": "password_app_worker",
    "app_gateway": "password_app_gateway",
    "app_models": "password_app_models",
    "app_retention": "password_app_retention",
}
URLS = {
    "migrator_url": "migrator",
    "api_url": "app_api",
    "worker_url": "app_worker",
    "gateway_url": "app_gateway",
    "models_url": "app_models",
    "retention_url": "app_retention",
}
TOKENS = (
    "gateway_token",
    "session_secret",
    "webhook_secret",
    "internal_token",
    "metrics_token",
    "scim_token",
    "connection_key",
)
IMAGES = {
    "TRACER_IMAGE": "tracer-app",
    "TRACER_OPERATIONS_IMAGE": "tracer-operations",
    "DATABASE_IMAGE": "tracer-database",
    "INGRESS_IMAGE": "tracer-ingress",
    "MODEL_FRONT_IMAGE": "tracer-model-front",
    "PROXY_IMAGE": "tracer-proxy",
}
CERTIFICATES = ("postgres", "gateway", "api", "model", "models")
DAYS = "397"


def openssl(*arguments: str) -> None:
    done = subprocess.run(["openssl", *arguments], capture_output=True, text=True)
    if done.returncode != 0:
        sys.exit(f"openssl failed: {done.stderr.strip()}")


def write(path: Path, value: str) -> None:
    path.write_text(value + "\n")


def authority(folder: Path, signing: Path) -> None:
    openssl(
        *("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "3650"),
        *("-subj", "/CN=Tracer internal authority", "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0"),
        *("-addext", "keyUsage=critical,keyCertSign,cRLSign"),
        *("-keyout", str(signing / "authority.key"), "-out", str(folder / "authority.crt")),
    )


def certificate(folder: Path, name: str, hosts: list[str], signing: Path) -> None:
    names = ",".join(f"{'IP' if h.replace('.', '').isdigit() else 'DNS'}:{h}" for h in hosts)
    extensions = folder / f"{name}.ext"
    write(
        extensions,
        f"subjectAltName={names}\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n"
        "keyUsage=critical,digitalSignature\nauthorityKeyIdentifier=keyid",
    )
    request = folder / f"{name}.csr"
    openssl(
        *(
            "req",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-subj",
            f"/CN={hosts[0]}",
        ),
        *("-keyout", str(folder / f"{name}.key"), "-out", str(request)),
    )
    openssl(
        *("x509", "-req", "-in", str(request), "-CA", str(folder / "authority.crt")),
        *(
            "-CAkey",
            str(signing / "authority.key"),
            "-CAserial",
            str(signing / "authority.srl"),
            "-CAcreateserial",
            "-days",
            DAYS,
        ),
        *("-extfile", str(extensions), "-out", str(folder / f"{name}.crt")),
    )
    request.unlink()
    extensions.unlink()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Create new random secrets, an internal certificate authority and the settings file for"
        " compose.production.yaml. Existing files are never changed."
    )
    parser.add_argument("folder", type=Path, help="a new folder outside the repository")
    parser.add_argument(
        "--host", required=True, help="the name reviewers open, for example tracer.example.com"
    )
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--registry", default="", help="prefix of the release images, ending in a slash")
    parser.add_argument("--release", default="release", help="tag of the release images")
    args = parser.parse_args()
    if shutil.which("openssl") is None:
        sys.exit("openssl is not installed")
    root = args.folder.resolve()
    if root.is_relative_to(Path(__file__).resolve().parent.parent):
        sys.exit("choose a folder outside the repository, so that no secret can be committed")
    if root.exists() and any(root.iterdir()):
        sys.exit(f"{root} is not empty; nothing was changed")
    os.umask(0o027)
    folder = root / "secrets"
    for name in ("secrets", "authority", "backups", "sources", "access"):
        (root / name).mkdir(parents=True)
    (root / "backups").chmod(0o770)
    passwords = {role: secrets.token_urlsafe(32) for role in ROLES}
    for role, name in ROLES.items():
        write(folder / name, passwords[role])
    for name, role in URLS.items():
        write(
            folder / name,
            f"postgresql+psycopg://{role}:{passwords[role]}@postgres:5432/tracer"
            "?sslmode=verify-full&sslrootcert=/run/secrets/authority",
        )
    for name in TOKENS:
        write(folder / name, secrets.token_urlsafe(48))
    write(folder / "first_admin", f"admin:{secrets.token_urlsafe(24)}")
    signing = root / "authority"
    authority(folder, signing)
    for name in CERTIFICATES:
        certificate(folder, name, [name, "localhost", "127.0.0.1"], signing)
    certificate(folder, "public", [args.host], signing)
    for path in folder.iterdir():
        path.chmod(0o640)
    (signing / "authority.key").chmod(0o600)
    address = args.host if args.port == 443 else f"{args.host}:{args.port}"
    settings = {
        **{variable: f"{args.registry}{name}:{args.release}" for variable, name in IMAGES.items()},
        "SECRETS_DIR": folder,
        "SECRETS_GID": os.getgid(),
        "BACKUPS_DIR": root / "backups",
        "SOURCES_DIR": root / "sources",
        "ACCESS_DIR": root / "access",
        "PUBLIC_URL": f"https://{address}",
        "PUBLIC_PORT": args.port,
        "STORAGE_ENCRYPTION": "",
        "STORAGE_KEY_REFERENCE": "",
        "MODEL_ENABLED": "true",
        "MODEL_DIGEST": "",
    }
    write(root / "production.env", "\n".join(f"{name}={value}" for name, value in settings.items()))
    print(f"Wrote {root / 'production.env'} and {len(list(folder.iterdir()))} files in {folder}.")
    print("Next: set STORAGE_ENCRYPTION and MODEL_DIGEST, replace public.crt and public.key with the")
    print("certificate of your organisation, and move authority/authority.key to offline storage.")


if __name__ == "__main__":
    main()
