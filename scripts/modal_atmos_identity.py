"""Check which AWS principal the named Modal secret authenticates as; no upload or encode.

Run after creating or rotating the `balag-atmos` key:

    modal run scripts/modal_atmos_identity.py --account ACCOUNT_ID

Only STS GetCallerIdentity is called (free). The result says whether the
principal is the expected `balag-atmos` user in the expected account; key
material never leaves the function and nothing is printed from the secret.
"""
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parents[1]
app = modal.App("balag-atmos-identity")
image = modal.Image.debian_slim(python_version="3.13").pip_install_from_requirements(
    str(ROOT / "scripts/atmos_upload_requirements.txt"))
secret = modal.Secret.from_name(
    "balag-atmos-aws", required_keys=["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"])


@app.function(image=image, secrets=[secret], timeout=120, max_containers=1)
def identity(account):
    import os

    import boto3
    from botocore.config import Config

    # Same explicit-key session as the upload worker; no profile or role fallback.
    session = boto3.Session(aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
                            aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
                            region_name="us-east-2")
    value = session.client("sts", config=Config(retries={"total_max_attempts": 1})).get_caller_identity()
    return {"account_matches": value["Account"] == account,
            "principal_is_balag_atmos": value["Arn"].endswith(":user/balag-atmos")}


@app.local_entrypoint()
def main(account: str):
    if not (account.isdigit() and len(account) == 12):
        raise SystemExit("--account must be the 12-digit AWS account ID")
    result = identity.remote(account)
    print(result)
    if not all(result.values()):
        raise SystemExit("The secret does not authenticate as balag-atmos in that account.")
