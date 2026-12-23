"""Deploy build/ to Amazon Bedrock AgentCore Runtime: one runtime per agent, from one code zip.

The leaves are A2A runtimes (port 9000, served at /), the orchestrator an HTTP runtime
(port 8080, /ping and /invocations). All four take only SigV4-signed calls. AgentCore runs
Python 3.14 on arm64, so the zip carries the pinned requirements as aarch64 wheels.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

ROLE = "strands-spec-agentcore"
PREFIX = "strands_spec_"
CARD = ".well-known/agent-card.json"
ENTRY = """import sys
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).parent / "agents" / "{project}"))

from app.main import app

uvicorn.run(app, host="0.0.0.0", port={port})
"""


def runtime_url(arn: str) -> str:
    """Where a runtime takes A2A calls: its whole ARN, percent-encoded, in the path."""
    return f"https://bedrock-agentcore.{arn.split(':')[3]}.amazonaws.com/runtimes/{quote(arn, safe='')}/invocations/"


class AgentCore:
    def __init__(self, loop: dict):
        self.loop, self.region = loop, loop["aws_region"]
        self.account = boto3.client("sts", region_name=self.region).get_caller_identity()["Account"]
        self.bucket = f"strands-spec-agentcore-{self.account}-{self.region}"
        self.ctl = boto3.client("bedrock-agentcore-control", region_name=self.region)
        self.s3 = boto3.client("s3", region_name=self.region)
        self.iam = boto3.client("iam")

    def runtimes(self) -> dict[str, dict]:
        """This build's runtimes, by agent name."""
        out, token = {}, None
        while True:
            page = self.ctl.list_agent_runtimes(**({"nextToken": token} if token else {}))
            for r in page["agentRuntimes"]:
                if r["agentRuntimeName"].startswith(PREFIX):
                    out[r["agentRuntimeName"].removeprefix(PREFIX)] = r
            token = page.get("nextToken")
            if not token:
                return out

    # ----------------------------------------------------------------- the code zip

    def package(self, build: Path, projects: dict[str, str], work: Path) -> str:
        """Upload the zip if S3 does not have it; return its key, which is a hash of its sources."""
        orch = self.loop["orchestrator"]["name"]
        entries = {
            f"run_{name}.py": ENTRY.format(project=project, port=8080 if name == orch else 9000)
            for name, project in projects.items()
        }
        code = {
            f"agents/{project}/{p.relative_to(build / project).as_posix()}": p
            for project in projects.values()
            for p in sorted((build / project / "app").rglob("*.py"))
        }
        requirements = build / projects[orch] / "requirements.txt"
        h = hashlib.sha256(requirements.read_bytes())
        for arc, text in [*entries.items(), *((a, p.read_text()) for a, p in code.items())]:
            h.update(f"{arc}\0{text}\0".encode())
        key = f"code/{h.hexdigest()[:16]}.zip"
        self.make_bucket()
        if self.s3.list_objects_v2(Bucket=self.bucket, Prefix=key).get("KeyCount"):
            return key

        deps, out = work / "deps", work / "agents.zip"
        shutil.rmtree(work, ignore_errors=True)
        deps.mkdir(parents=True)
        platforms = [x for p in ("manylinux2014_aarch64", "manylinux_2_28_aarch64") for x in ("--platform", p)]
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--no-warn-conflicts",
                        "--break-system-packages", "--target", str(deps), *platforms, "--implementation", "cp",
                        "--python-version", "3.14", "--only-binary=:all:", "-r", str(requirements)], check=True)  # fmt: skip
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:

            def add(arc: str, data: bytes) -> None:
                info = zipfile.ZipInfo(arc)
                info.external_attr, info.compress_type = 0o644 << 16, zipfile.ZIP_DEFLATED
                z.writestr(info, data)

            for p in sorted(deps.rglob("*")):
                if p.is_file() and "__pycache__" not in p.parts:
                    add(p.relative_to(deps).as_posix(), p.read_bytes())
            for arc, text in entries.items():
                add(arc, text.encode())
            for arc, p in code.items():
                add(arc, p.read_bytes())
        print(f"code zip {out.stat().st_size / 1e6:.1f} MB -> s3://{self.bucket}/{key}", flush=True)
        self.s3.upload_file(str(out), self.bucket, key)
        return key

    def make_bucket(self) -> None:
        try:
            self.s3.head_bucket(Bucket=self.bucket)
        except ClientError as e:
            if e.response["Error"]["Code"] not in ("404", "NoSuchBucket"):
                raise
            where = {} if self.region == "us-east-1" else {"CreateBucketConfiguration": {"LocationConstraint": self.region}}
            self.s3.create_bucket(Bucket=self.bucket, **where)
            block = ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
            self.s3.put_public_access_block(Bucket=self.bucket, PublicAccessBlockConfiguration=dict.fromkeys(block, True))

    # ----------------------------------------------------------------- the role

    def policy(self) -> dict:
        """The specs' models, web grounding, this build's own runtimes, logs, the code zip."""
        models = sorted({leaf["model"] for leaf in self.loop["leaves"].values()})
        mine = f"{self.region}:{self.account}"
        runtimes = f"arn:aws:bedrock-agentcore:{mine}:runtime/{PREFIX}*"

        def allow(actions: list[str], resources: list[str]) -> dict:
            return {"Effect": "Allow", "Action": actions, "Resource": resources}

        return {
            "Version": "2012-10-17",
            "Statement": [
                allow(
                    ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                    [f"arn:aws:bedrock:{mine}:inference-profile/{m}" for m in models]
                    + [f"arn:aws:bedrock:*::foundation-model/{m.split('.', 1)[1]}" for m in models],
                ),
                allow(["bedrock:InvokeTool"], [f"arn:aws:bedrock::{self.account}:system-tool/amazon.nova_grounding"]),
                allow(["bedrock-agentcore:InvokeAgentRuntime", "bedrock-agentcore:GetAgentCard"], [runtimes]),
                allow(
                    ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents",
                     "logs:DescribeLogStreams", "logs:DescribeLogGroups"],
                    [f"arn:aws:logs:{mine}:*"],
                ),
                allow(["s3:GetObject"], [f"arn:aws:s3:::{self.bucket}/*"]),
            ],
        }  # fmt: skip

    def make_role(self) -> str:
        trust = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                    "Condition": {"StringEquals": {"aws:SourceAccount": self.account}},
                }
            ],
        }
        created = False
        try:
            arn = self.iam.get_role(RoleName=ROLE)["Role"]["Arn"]
        except self.iam.exceptions.NoSuchEntityException:
            arn = self.iam.create_role(RoleName=ROLE, AssumeRolePolicyDocument=json.dumps(trust))["Role"]["Arn"]
            created = True
        self.iam.put_role_policy(RoleName=ROLE, PolicyName="runtime", PolicyDocument=json.dumps(self.policy()))
        if created:
            time.sleep(10)  # until AgentCore can assume a new role
        return arn

    # ----------------------------------------------------------------- the runtimes

    def wait(self, rid: str) -> dict:
        for _ in range(400):
            r = self.ctl.get_agent_runtime(agentRuntimeId=rid)
            if r["status"].endswith("FAILED"):
                raise SystemExit(f"{r['agentRuntimeName']}: {r['status']}: {r.get('failureReason')}")
            if r["status"] == "READY":
                return r
            time.sleep(3)
        raise SystemExit(f"{rid}: not READY after 20 minutes")

    def spec(self, name: str, key: str, role: str, env: dict[str, str]) -> dict:
        source = {"s3": {"bucket": self.bucket, "prefix": key}}
        code = {"code": source, "runtime": "PYTHON_3_14", "entryPoint": [f"run_{name}.py"]}
        return {
            "agentRuntimeArtifact": {"codeConfiguration": code},
            "roleArn": role,
            "networkConfiguration": {"networkMode": "PUBLIC"},
            "protocolConfiguration": {"serverProtocol": "A2A" if name in self.loop["leaves"] else "HTTP"},
            "environmentVariables": {"AWS_REGION": self.region, **env},
        }

    def apply(self, build: Path, projects: dict[str, str], work: Path) -> None:
        """Create the runtimes that are missing, all at once, then update those that differ.

        Two steps because the URLs in their environment hold ARNs, which exist only after the create.
        """
        key, role, have = self.package(build, projects, work), self.make_role(), self.runtimes()
        for name in projects:
            if name not in have:
                print(f"{PREFIX + name}: creating, which can take 10 minutes", flush=True)
                have[name] = self.ctl.create_agent_runtime(agentRuntimeName=PREFIX + name, **self.spec(name, key, role, {}))
        urls = {name: runtime_url(have[name]["agentRuntimeArn"]) for name in projects}
        cards = {f"{n.upper()}_AGENT_CARD_URL": urls[n] + CARD for n in self.loop["leaves"]}

        def settle(name: str) -> None:
            rid, now = have[name]["agentRuntimeId"], self.wait(have[name]["agentRuntimeId"])
            env = {"A2A_URL": urls[name]} if name in self.loop["leaves"] else cards
            want, note = self.spec(name, key, role, env), "up to date"
            if any(now.get(k) != v for k, v in want.items()):
                self.ctl.update_agent_runtime(agentRuntimeId=rid, **want)
                now, note = self.wait(rid), "updated"
            print(f"{PREFIX + name}: {note}, version {now['agentRuntimeVersion']} {now['status']}", flush=True)

        with ThreadPoolExecutor() as pool:
            list(pool.map(settle, projects))

    def destroy(self) -> None:
        """Delete the runtimes, then the role and the bucket that apply made."""
        have = self.runtimes()
        for name, r in have.items():
            self.ctl.delete_agent_runtime(agentRuntimeId=r["agentRuntimeId"])
            print(f"deleted {PREFIX + name}")
        while self.runtimes():
            time.sleep(3)
        try:
            self.iam.delete_role_policy(RoleName=ROLE, PolicyName="runtime")
            self.iam.delete_role(RoleName=ROLE)
            print(f"deleted role {ROLE}")
        except self.iam.exceptions.NoSuchEntityException:
            pass
        try:
            objects = self.s3.list_objects_v2(Bucket=self.bucket).get("Contents", [])
            for o in objects:
                self.s3.delete_object(Bucket=self.bucket, Key=o["Key"])
            self.s3.delete_bucket(Bucket=self.bucket)
            print(f"deleted bucket {self.bucket}")
        except self.s3.exceptions.NoSuchBucket:
            pass

    def lines(self, prompt: str):
        """The deployed orchestrator's reply to one prompt, a JSON line at a time."""
        name = self.loop["orchestrator"]["name"]
        have = self.runtimes()
        if name not in have:
            raise SystemExit(f"{PREFIX + name} is not deployed: run `make apply`")
        client = boto3.client("bedrock-agentcore", region_name=self.region,
                              config=Config(read_timeout=900, retries={"total_max_attempts": 1}))  # fmt: skip
        reply = client.invoke_agent_runtime(
            agentRuntimeArn=have[name]["agentRuntimeArn"],
            runtimeSessionId=str(uuid.uuid4()),
            contentType="application/json",
            accept="application/x-ndjson",
            payload=json.dumps({"prompt": prompt}).encode(),
        )
        yield from reply["response"].iter_lines()
