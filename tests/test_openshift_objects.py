from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lab.backends.skypilot import project_slug
from lab.openshift import gpus
from lab.openshift.gpus import GpuChoice
from lab.openshift.objects import (
    NO_PROXY,
    OcpJobSpec,
    OcpSettings,
    namespace_objects,
    parse_mount,
    runs_dir_hash,
    segment_job,
    segment_job_name,
)

JOB = "20261202-101500-a1b2c3"
CLOSE = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
S = OcpSettings(namespace="ns1", lab_spec="laboratory @ git+https://x@v1")


def make_spec(**kw):
    base = dict(
        job_id=JOB,
        project="tempotron-capacity",
        runs_dir_hash="abcd1234abcd1234",
        command="uv run python train.py",
        gpu=GpuChoice("H100", gpus.FAMILY_PRODUCTS["H100"], 2),
        cpus=None,
        memory=None,
        timeout_s=None,
        expires_at=NOW,
        mounts=[],
        secret_env=[],
        submitted_at=NOW,
        lab_version="0.13.0",
    )
    base.update(kw)
    return OcpJobSpec(**base)


SPEC = make_spec()


def test_resolve_family_and_raw_label_and_unknown():
    c = gpus.resolve("H100:2")
    assert (c.cap_key, c.count) == ("H100", 2)
    assert c.products == gpus.FAMILY_PRODUCTS["H100"]
    r = gpus.resolve("NVIDIA-H100-80GB-HBM3:1")
    assert r.cap_key == "NVIDIA-H100-80GB-HBM3" and r.products == ("NVIDIA-H100-80GB-HBM3",)
    assert gpus.resolve("L4").count == 1
    with pytest.raises(ValueError):
        gpus.resolve("Z9:1")
    with pytest.raises(ValueError):
        gpus.resolve("H100:0")


def test_resolve_narrows_to_known_products():
    known = {"NVIDIA-H100-PCIe", "NVIDIA-L4"}
    assert gpus.resolve("H100:1", known).products == ("NVIDIA-H100-PCIe",)
    with pytest.raises(ValueError, match="NVIDIA-L4"):
        gpus.resolve("T4:1", known)


def test_resolve_cpu_only():
    for v in (None, "", "  "):
        assert gpus.resolve(v) == GpuChoice("CPU", (), 0)


def test_segment_job_enforces_window_and_gpu():
    job = segment_job(SPEC, 3, 3600, CLOSE, None, S)
    pod = job["spec"]["template"]["spec"]
    assert job["spec"]["activeDeadlineSeconds"] == 3600
    assert job["spec"]["backoffLimit"] == 0 and pod["restartPolicy"] == "Never"
    assert job["spec"]["ttlSecondsAfterFinished"] == 3600
    assert pod["terminationGracePeriodSeconds"] == 600
    assert pod["automountServiceAccountToken"] is False
    assert "serviceAccountName" not in pod
    c = pod["containers"][0]
    assert c["command"] == ["python", "/lab-wrapper/wrapper.py"]
    assert c["resources"]["limits"]["nvidia.com/gpu"] == "2"
    assert c["resources"]["requests"]["nvidia.com/gpu"] == "2"
    assert {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"} in pod[
        "tolerations"
    ]
    terms = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    assert terms["nodeSelectorTerms"][0]["matchExpressions"][0]["values"] == list(SPEC.gpu.products)
    assert "runAsUser" not in json.dumps(pod)
    env = {e["name"]: e.get("value") for e in c["env"]}
    assert env["LAB_WINDOW_CLOSE_AT"] == CLOSE.isoformat() and env["LAB_SEGMENT"] == "3"
    assert env["LAB_GRACE_S"] == "600" and env["LAB_DATA"] == "/lab-data"
    assert "LAB_TIMEOUT_REMAINING_S" not in env
    assert env["LAB_COMMAND"] == SPEC.command and env["UV_LINK_MODE"] == "hardlink"
    assert "UV_DEFAULT_INDEX" not in env and "HTTPS_PROXY" not in env


def test_segment_pods_hardlink_from_the_shared_cache():
    """F7 (live): with ``UV_LINK_MODE=copy`` every job's venv was a full copy of its packages
    (135 MB for a tiny project; several GB per shard for a CUDA stack). The uv cache and the
    job's venv are on the same volume, so the venv hardlinks from the cache -- uv falls back to
    copying by itself when a hardlink fails -- and nothing the lab renders asks for copies."""
    job = segment_job(SPEC, 1, 3600, CLOSE, None, S)
    [c] = job["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e.get("value") for e in c["env"]}
    assert env["UV_LINK_MODE"] == "hardlink"
    # One mount holds both the cache and the job directories (the wrapper's venv/): a hardlink
    # cannot cross filesystems.
    assert env["UV_CACHE_DIR"] == f"{env['LAB_DATA']}/uv-cache"
    [data] = [m for m in c["volumeMounts"] if m["mountPath"] == env["LAB_DATA"]]
    assert "subPath" not in data and not data.get("readOnly")
    rendered = json.dumps([job, *namespace_objects(S, token="t", wrapper_source="")])
    assert '"copy"' not in rendered


def test_timeout_index_proxy_env():
    s = S.model_copy(update={"index_url": "https://idx/simple", "https_proxy": "http://p:3128"})
    job = segment_job(SPEC, 1, 60, CLOSE, 900, s)
    env = {e["name"]: e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["LAB_TIMEOUT_REMAINING_S"] == "900"
    assert env["UV_DEFAULT_INDEX"] == "https://idx/simple" and env["HTTPS_PROXY"] == "http://p:3128"


def test_naive_close_at_refused():
    with pytest.raises(ValueError):
        segment_job(SPEC, 1, 60, CLOSE.replace(tzinfo=None), None, S)


def test_cpu_only_job_has_no_gpu_bits():
    spec = make_spec(gpu=gpus.resolve(None))
    job = segment_job(spec, 1, 60, CLOSE, None, S)
    pod = job["spec"]["template"]["spec"]
    text = json.dumps(job)
    assert "nvidia" not in text
    assert "tolerations" not in pod and "affinity" not in pod
    c = pod["containers"][0]
    assert c["resources"]["requests"] == {"cpu": "1", "memory": "2Gi"}
    assert c["resources"]["limits"] == c["resources"]["requests"]


def test_resources_from_spec_cpus_memory():
    for mem in ("32GB", "32", "32Gi"):
        job = segment_job(make_spec(cpus=8, memory=mem), 1, 60, CLOSE, None, S)
        r = job["spec"]["template"]["spec"]["containers"][0]["resources"]
        assert r["requests"]["cpu"] == "8" and r["requests"]["memory"] == "32Gi"
        assert r["limits"] == r["requests"]
        assert r["limits"]["nvidia.com/gpu"] == "2"


def test_labels_prove_ownership():
    job = segment_job(SPEC, 3, 60, CLOSE, None, S)
    for labels in (job["metadata"]["labels"], job["spec"]["template"]["metadata"]["labels"]):
        assert labels["lab-job-id"] == JOB
        assert labels["lab-project"] == project_slug("tempotron-capacity")
        assert labels["lab-runs-dir"] == SPEC.runs_dir_hash
        assert labels["lab-segment"] == "3"
        assert labels["app.kubernetes.io/managed-by"] == "laboratory"
    anon = segment_job(make_spec(project=None), 1, 60, CLOSE, None, S)
    assert "lab-project" not in anon["metadata"]["labels"]


def test_runs_dir_hash_is_stable_16_hex(tmp_path: Path):
    h = runs_dir_hash(tmp_path)
    assert len(h) == 16 and h == runs_dir_hash(tmp_path / ".")
    int(h, 16)


def test_job_name_fits_63():
    n = segment_job_name(JOB, 12, "a-very-long-project-name-that-needs-trimming-to-fit")
    assert len(n) <= 63 and n.endswith("-s12") and JOB in n
    assert segment_job(SPEC, 12, 60, CLOSE, None, S)["metadata"]["name"].endswith("-s12")


def test_secret_env_uses_envfrom_not_values():
    spec = make_spec(secret_env=["wandb-creds", "hf"])
    c = segment_job(spec, 1, 60, CLOSE, None, S)["spec"]["template"]["spec"]["containers"][0]
    assert c["envFrom"] == [{"secretRef": {"name": "wandb-creds"}}, {"secretRef": {"name": "hf"}}]
    assert all("secret" not in json.dumps(e).lower() for e in c["env"])


def test_extra_mounts_rendered_and_lab_data_reserved():
    spec = make_spec(mounts=["datasets:/data:ro", "scratch:/scratch"])
    pod = segment_job(spec, 1, 60, CLOSE, None, S)["spec"]["template"]["spec"]
    mounts = {m["mountPath"]: m for m in pod["containers"][0]["volumeMounts"]}
    assert mounts["/data"]["readOnly"] is True and mounts["/scratch"]["readOnly"] is False
    assert {"/lab-data", "/lab-wrapper"} <= set(mounts)
    claims = {v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"] if "persistentVolumeClaim" in v}
    assert {"datasets", "scratch", "lab-data"} == claims
    assert parse_mount("p:/x/y:ro") == ("p", "/x/y", True)
    assert parse_mount("p:/x") == ("p", "/x", False)
    for bad in ("p:rel", "p:/lab-data", "p:/lab-data/sub", "p:/lab-wrapper", "p", "p:/x:rw", "p:/lab-data/../lab-data", "p://lab-data", "p://lab-wrapper/x", "p:/", "p://", "Bad_Name:/x", "-a:/x", "a-:/x", "p:/dev/shm", "p:/dev/shm/x", "p://dev//shm"):
        with pytest.raises(ValueError):
            parse_mount(bad)


@pytest.mark.parametrize(("gpu", "memory", "size"), [
    (GpuChoice("H100", ("NVIDIA-H100-80GB-HBM3",), 2), None, "32Gi"),  # the GPU default
    (GpuChoice("H100", ("NVIDIA-H100-80GB-HBM3",), 1), "64GB", "64Gi"),
    (GpuChoice("CPU", (), 0), None, "2Gi"),  # a CPU-only job too
])
def test_every_segment_pod_gets_a_memory_backed_dev_shm(gpu, memory, size):
    """final2 I2: the runtime's default /dev/shm is 64 MiB -- NCCL (torch DDP) and DataLoader
    workers die on it. A memory-backed emptyDir at /dev/shm, as large as the pod's memory limit
    (its pages count against that limit), on every segment pod."""
    pod = segment_job(make_spec(gpu=gpu, memory=memory), 1, 60, CLOSE, None,
                      S)["spec"]["template"]["spec"]
    [run] = pod["containers"]
    assert {"name": "dshm", "mountPath": "/dev/shm"} in run["volumeMounts"]
    assert {"name": "dshm", "emptyDir": {"medium": "Memory", "sizeLimit": size}} in pod["volumes"]
    assert run["resources"]["limits"]["memory"] == size


def objs(token="tok-SECRET-123"):
    return namespace_objects(S, token=token, wrapper_source="print('hi')\n")


def by_kind(items, kind, name=None):
    return [
        o for o in items if o["kind"] == kind and (name is None or o["metadata"]["name"] == name)
    ]


def test_namespace_objects_have_no_route_and_pvc_is_rwx():
    items = objs()
    kinds = {o["kind"] for o in items}
    assert not kinds & {"Route", "Ingress", "ClusterRole", "ClusterRoleBinding"}
    assert {"PersistentVolumeClaim", "ServiceAccount", "Role", "RoleBinding", "Secret",
            "ConfigMap", "Deployment", "Service"} <= kinds
    pvc = by_kind(items, "PersistentVolumeClaim", "lab-data")[0]
    assert pvc["spec"]["accessModes"] == ["ReadWriteMany"]
    assert pvc["spec"]["resources"]["requests"]["storage"] == "200Gi"
    assert "storageClassName" not in pvc["spec"]
    assert {o["metadata"]["name"] for o in by_kind(items, "ConfigMap")} == {"lab-wrapper", "lab-cancel"}
    assert by_kind(items, "ConfigMap", "lab-wrapper")[0]["data"]["wrapper.py"] == "print('hi')\n"
    assert by_kind(items, "Service", "lab-controller")[0]["spec"]["ports"][0]["port"] == 8080
    for o in items:
        assert o["metadata"]["labels"]["app.kubernetes.io/managed-by"] == "laboratory"
        assert o["metadata"]["namespace"] == "ns1"
    sc = namespace_objects(S.model_copy(update={"storage_class": "cephfs"}), token="t", wrapper_source="")
    assert by_kind(sc, "PersistentVolumeClaim")[0]["spec"]["storageClassName"] == "cephfs"


def test_role_grants_only_namespaced_resources():
    items = objs()
    assert not by_kind(items, "ClusterRole")
    role = by_kind(items, "Role")[0]
    res = {r for rule in role["rules"] for r in rule["resources"]}
    assert res <= {"jobs", "pods", "pods/log", "configmaps", "events"}
    assert by_kind(items, "RoleBinding")[0]["roleRef"]["kind"] == "Role"


def test_controller_deployment_and_token_only_in_secret():
    items = objs()
    dep = by_kind(items, "Deployment", "lab-controller")[0]
    assert dep["spec"]["strategy"]["type"] == "Recreate" and dep["spec"]["replicas"] == 1
    pod = dep["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "lab-controller"
    c = pod["containers"][0]
    assert c["readinessProbe"]["httpGet"] == {"path": "/healthz", "port": 8080}
    assert c["resources"] == {
        "requests": {"cpu": "100m", "memory": "256Mi"},
        "limits": {"cpu": "500m", "memory": "512Mi"},
    }
    cmd = c["command"][-1]
    assert "--tool-dir" not in cmd
    assert "exec /lab-data/tools/bin/lab openshift controller --namespace ns1" in cmd
    env = {e["name"]: e for e in c["env"]}
    assert env["UV_TOOL_DIR"]["value"] == "/lab-data/tools/envs"
    assert env["UV_TOOL_BIN_DIR"]["value"] == "/lab-data/tools/bin"
    assert env["HOME"]["value"] == "/tmp/home"
    assert env["UV_CACHE_DIR"]["value"] == "/lab-data/uv-cache"
    assert env["LAB_OCP_LAB_SPEC"]["value"] == S.lab_spec
    ref = next(e for e in c["env"] if "valueFrom" in e)["valueFrom"]["secretKeyRef"]
    assert ref == {"name": "lab-controller-token", "key": "token"}
    assert c["volumeMounts"] == [{"name": "lab-data", "mountPath": "/lab-data"}]
    assert "runAsUser" not in json.dumps(items)
    secret = by_kind(items, "Secret", "lab-controller-token")[0]
    assert secret["stringData"] == {"token": "tok-SECRET-123"}
    rest = [o for o in items if o is not secret]
    assert "tok-SECRET-123" not in json.dumps(rest)


def test_settings_from_env(monkeypatch):
    for k in ("LAB_OCP_IMAGE", "LAB_OCP_LAB_SPEC", "LAB_OCP_STORAGE_CLASS",
              "LAB_OCP_INDEX_URL", "LAB_OCP_HTTPS_PROXY"):
        monkeypatch.delenv(k, raising=False)
    d = OcpSettings.from_env("n")
    # M9: pinned to the digest the sandbox pulled, so a re-tag upstream changes nothing here.
    assert d.image == ("ghcr.io/astral-sh/uv:python3.12-bookworm@"
                       "sha256:85d4cb1afa769a7338e095b927bee941cf5ec92266c7424b3f6c0f2748567248")
    assert d.lab_spec.startswith("laboratory[openshift] @ git+https://github.com/")
    assert d.storage_class is None and d.index_url is None and d.https_proxy is None
    monkeypatch.setenv("LAB_OCP_IMAGE", "img:1")
    monkeypatch.setenv("LAB_OCP_STORAGE_CLASS", "  ")
    monkeypatch.setenv("LAB_OCP_HTTPS_PROXY", "http://p")
    s = OcpSettings.from_env("n")
    assert s.image == "img:1" and s.storage_class is None and s.https_proxy == "http://p"


def test_spec_round_trips_through_json():
    spec = make_spec()
    back = OcpJobSpec.model_validate_json(spec.model_dump_json())
    assert back == spec and isinstance(back.gpu, GpuChoice)
    assert back.gpu.products == gpus.FAMILY_PRODUCTS["H100"]


def test_mount_hardening():
    assert parse_mount("a.b-c:/x") == ("a.b-c", "/x", False)
    assert parse_mount("p://x//y") == ("p", "/x/y", False)
    with pytest.raises(ValueError, match="/data"):
        segment_job(make_spec(mounts=["a:/data", "b:/data/"]), 1, 60, CLOSE, None, S)
    with pytest.raises(ValueError):
        parse_mount("a" * 254 + ":/x")
    with pytest.raises(ValueError, match="DNS-1123"):  # `$` matched before a trailing newline
        parse_mount("data\n:/x")


def test_memory_units_validated():
    from lab.openshift.objects import k8s_memory

    assert k8s_memory("4.5GiB") == "4.5Gi" and k8s_memory("512Mi") == "512Mi"
    for bad in ("512MB", "1TB", "lots"):
        with pytest.raises(ValueError, match="memory"):
            k8s_memory(bad)


def test_gpu_job_without_products_refused():
    with pytest.raises(ValueError, match="product"):
        segment_job(make_spec(gpu=GpuChoice("H100", (), 1)), 1, 60, CLOSE, None, S)


def test_no_proxy_set_with_https_proxy_on_both_containers():
    # F14: the API server's in-pod names too (its service IP is the controller client's own
    # business: kube.api_client never proxies it).
    s = S.model_copy(update={"https_proxy": "http://p:3128"})
    want = "localhost,127.0.0.1,.svc,.cluster.local,kubernetes.default.svc,kubernetes.default"
    c = segment_job(SPEC, 1, 60, CLOSE, None, s)["spec"]["template"]["spec"]["containers"][0]
    assert {e["name"]: e.get("value") for e in c["env"]}["NO_PROXY"] == want
    dep = by_kind(namespace_objects(s, token="t", wrapper_source=""), "Deployment")[0]
    cenv = dep["spec"]["template"]["spec"]["containers"][0]["env"]
    assert {e["name"]: e.get("value") for e in cenv}["NO_PROXY"] == want
    plain = segment_job(SPEC, 1, 60, CLOSE, None, S)["spec"]["template"]["spec"]["containers"][0]
    assert "NO_PROXY" not in {e["name"] for e in plain["env"]}


def test_role_lets_the_controller_record_events() -> None:
    # The controller emits LabGpuReleaseUnconfirmed Events; reading them is not enough.
    role = by_kind(objs(), "Role")[0]
    [rule] = [r for r in role["rules"] if "events" in r["resources"]]
    assert {"create", "patch"} <= set(rule["verbs"])


def test_no_project_names_the_job_from_its_id_alone(tmp_path: Path, monkeypatch):
    # R24: a spec without a project must never be named after whatever directory the controller
    # pod runs in; the name has to be derivable from the spec alone.
    import lab.backends.skypilot as sp

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sp, "current_project", lambda: "controller-cwd")
    assert segment_job_name(JOB, 2, None) == f"lab-{JOB}-s2"
    job = segment_job(make_spec(project=None), 1, 60, CLOSE, None, S)
    assert job["metadata"]["name"] == f"lab-{JOB}-s1"
    assert "lab-project" not in job["metadata"]["labels"]



def test_long_name_drops_the_slug_never_the_job_id():  # M4
    real = segment_job_name(JOB, 12345, "a-very-long-project-name-that-needs-trimming-to-fit")
    assert real.startswith("lab-a-very-") and real.endswith(f"-{JOB}-s12345")  # fits: slug kept
    long_id = "x" * 44  # with the 11-char slug the cluster name is 60 chars; "-s10" makes 64
    n = segment_job_name(long_id, 10, "a-very-long-project-name-that-needs-trimming-to-fit")
    assert n == f"lab-{long_id}-s10" and len(n) <= 63
    with pytest.raises(ValueError):
        segment_job_name("y" * 58, 1, None)  # even without a slug it can't fit whole


def test_spec_env_reaches_the_container_after_the_labs_own():
    spec = make_spec(env={"LAB_SEED": "7", "LAB_RUN_ID": JOB})
    job = segment_job(spec, 1, 3600, CLOSE, None, S)
    env = job["spec"]["template"]["spec"]["containers"][0]["env"]
    names = [e["name"] for e in env]
    assert names[-2:] == ["LAB_RUN_ID", "LAB_SEED"]
    values = {e["name"]: e.get("value") for e in env}
    assert values["LAB_SEED"] == "7" and values["LAB_RUN_ID"] == JOB
    assert values["LAB_COMMAND"] == spec.command  # the command itself carries no env prefix
    back = OcpJobSpec.model_validate_json(spec.model_dump_json())
    assert back.env == {"LAB_SEED": "7", "LAB_RUN_ID": JOB}


@pytest.mark.parametrize("name", ["LAB_WINDOW_CLOSE_AT", "LAB_JOB_ID", "LAB_COMMAND", "1BAD",
                                  "A-B", ""])
def test_spec_env_refuses_the_wrappers_names_and_non_names(name: str):
    with pytest.raises(ValueError):
        make_spec(env={name: "x"})
    # and segment_job holds the line for a spec built around the validator
    spec = make_spec().model_copy(update={"env": {name: "x"}})
    with pytest.raises(ValueError):
        segment_job(spec, 1, 3600, CLOSE, None, S)


@pytest.mark.parametrize("name", ["HOME", "UV_CACHE_DIR", "UV_LINK_MODE"])
def test_spec_env_cannot_override_what_the_lab_renders(name: str):
    with pytest.raises(ValueError, match="collides"):
        segment_job(make_spec(env={name: "/x"}), 1, 3600, CLOSE, None, S)


def test_spec_without_env_still_loads():
    """A spec.json written before `env` existed loads with an empty env."""
    data = json.loads(make_spec().model_dump_json())
    data.pop("env")
    assert OcpJobSpec.model_validate(data).env == {}


# ------------------------------------------------------------------ Task 13 (live findings)


@pytest.mark.parametrize("spec", [SPEC, make_spec(gpu=gpus.resolve(None))], ids=["gpu", "cpu"])
def test_segment_pod_has_the_jobs_deadline(spec: OcpJobSpec):
    """R31a: the pod carries the Job's deadline too -- a fourth, kubelet-enforced stop layer, and
    what puts segment pods in the ``Terminating`` quota scope (not the controller's)."""
    job = segment_job(spec, 2, 1234, CLOSE, None, S)
    pod = job["spec"]["template"]["spec"]
    assert job["spec"]["activeDeadlineSeconds"] == 1234
    assert pod["activeDeadlineSeconds"] == job["spec"]["activeDeadlineSeconds"]


def test_doctor_quota_scopes_agree_with_the_rendered_segment_pod():
    """``lab doctor``'s ``ocp_quota`` assumes segment pods are Terminating + NotBestEffort: derive
    both from the manifest itself, so the check and the pod cannot drift apart."""
    from lab.openshift.checks import _applies

    for spec in (SPEC, make_spec(gpu=gpus.resolve(None))):
        pod = segment_job(spec, 1, 60, CLOSE, None, S)["spec"]["template"]["spec"]
        terminating = pod.get("activeDeadlineSeconds") is not None
        best_effort = not any(c["resources"].get("requests") or c["resources"].get("limits")
                              for c in pod["containers"])
        assert terminating and not best_effort
        assert _applies({"scopes": ["Terminating"]}) is True
        assert _applies({"scopes": ["NotBestEffort"]}) is True
        assert _applies({"scopes": ["NotTerminating"]}) is False  # the controller's scope
        assert _applies({"scopes": ["BestEffort"]}) is False


def test_controller_has_a_liveness_probe_with_five_minutes_of_tolerance():
    """I2: /healthz turns 503 once the tick loop has stalled; the liveness probe restarts the
    container on it -- but only after >= 5 minutes of failures, and never during the startup
    (the `uv tool install` before the server listens), which the startup probe covers."""
    dep = by_kind(objs(), "Deployment", "lab-controller")[0]
    c = dep["spec"]["template"]["spec"]["containers"][0]
    assert c["readinessProbe"] == {"httpGet": {"path": "/healthz", "port": 8080},
                                   "periodSeconds": 10}  # unchanged
    live = c["livenessProbe"]
    assert live["httpGet"] == {"path": "/healthz", "port": 8080}
    assert live["periodSeconds"] * live["failureThreshold"] >= 300
    start = c["startupProbe"]
    assert start["httpGet"] == {"path": "/healthz", "port": 8080}
    assert start["periodSeconds"] * start["failureThreshold"] >= 15 * 60


def test_gpu_pods_default_to_4_cpus_and_16_gib_per_gpu():
    """I7 (R13 revisited): a GPU pod with 1 CPU / 2 GiB starves its GPUs (data loading, the
    CUDA context alone). With no --cpus/--memory a GPU segment asks for 4 CPUs and 16 GiB per
    GPU, requests = limits; a CPU-only job keeps 1 CPU / 2 GiB; an explicit value wins."""
    from lab.openshift.objects import default_resources

    r = segment_job(SPEC, 1, 60, CLOSE, None, S)["spec"]["template"]["spec"]["containers"][0][
        "resources"]
    assert r["requests"] == {"cpu": "8", "memory": "32Gi", "nvidia.com/gpu": "2"}
    assert r["limits"] == r["requests"]
    one = make_spec(gpu=GpuChoice("H100", gpus.FAMILY_PRODUCTS["H100"], 1), cpus=6)
    r = segment_job(one, 1, 60, CLOSE, None, S)["spec"]["template"]["spec"]["containers"][0][
        "resources"]
    assert (r["requests"]["cpu"], r["requests"]["memory"]) == ("6", "16Gi")
    assert default_resources(0) == (1, "2Gi") and default_resources(3) == (12, "48Gi")


def _quantity_maps(obj, path=""):
    """Every ``requests``/``limits`` map under a ``resources`` key, anywhere in ``obj``."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "resources" and isinstance(v, dict):
                for kind in ("requests", "limits"):
                    if isinstance(v.get(kind), dict):
                        yield f"{path}.resources.{kind}", v[kind]
            yield from _quantity_maps(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _quantity_maps(v, f"{path}.{i}")


def test_every_resource_quantity_is_a_string():
    """F13 (live, CRITICAL): ``nvidia.com/gpu: 1`` (an int) -- the API server would have taken
    it, but kubernetes 37 validates every call client-side and refuses anything but a string
    for a quantity, so the controller (installed unlocked: it got 37) could never create a GPU
    segment Job. Every quantity the lab renders is a string, whatever the job asks for."""
    full = S.model_copy(update={"storage_class": "cephfs", "index_url": "https://i/simple",
                                "https_proxy": "http://p:3128"})
    bodies = [
        segment_job(make_spec(gpu=gpus.resolve(None)), 1, 60, CLOSE, None, S),
        segment_job(make_spec(gpu=gpus.resolve("H100:1")), 1, 60, CLOSE, None, S),
        segment_job(make_spec(cpus=16, memory="128GB", mounts=["d:/data:ro"],
                              secret_env=["hf"], env={"LAB_SEED": "1"}), 2, 60, CLOSE, 90, full),
        *namespace_objects(full, token="t", wrapper_source="",
                           lab_wheel=("laboratory-0.14.0-py3-none-any.whl", b"PK")),
    ]
    found = [(p, m) for b in bodies for p, m in _quantity_maps(b)]
    assert len(found) == 3 * 2 + 2 + 1  # each Job's two, the controller's two, the PVC's
    for where, quantities in found:
        for name, value in quantities.items():
            assert type(value) is str, f"{where}.{name} = {value!r} ({type(value).__name__})"
    gpu = bodies[1]["spec"]["template"]["spec"]["containers"][0]["resources"]
    assert gpu["requests"]["nvidia.com/gpu"] == gpu["limits"]["nvidia.com/gpu"] == "1"


# ------------------------------------------------------------------ F17: setup's settings reach the pods

#: Settings of a cluster with no internet: an image mirror, an internal index (no credentials:
#: they render as plain env) and an egress proxy. Every host is ``.invalid``.
MIRROR = ("registry.mirror.invalid/astral-sh/uv:python3.12-bookworm@sha256:"
          "85d4cb1afa769a7338e095b927bee941cf5ec92266c7424b3f6c0f2748567248")
INDEX = "https://pypi.mirror.invalid/simple/"
PROXY = "http://proxy.mirror.invalid:3128"
AIRGAPPED = OcpSettings(namespace="ns1", image=MIRROR,
                        lab_spec="laboratory[openshift] @ file:///lab-wheel/lab.whl",
                        storage_class="cephfs", index_url=INDEX, https_proxy=PROXY)


def controller_env(items) -> dict[str, str]:
    """The controller container's literal env, as its process reads it (the token is a
    ``valueFrom`` of its Secret, not a setting)."""
    [c] = by_kind(items, "Deployment", "lab-controller")[0]["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e["value"] for e in c["env"] if "value" in e}


def container_env(job) -> dict[str, str]:
    [c] = job["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e.get("value") for e in c["env"]}


@pytest.mark.parametrize("given", [AIRGAPPED, S], ids=["mirror-index-proxy", "defaults"])
def test_the_controller_reads_back_the_settings_setup_rendered(given: OcpSettings):
    """F17 (live): set up with ``LAB_OCP_HTTPS_PROXY``, a job printing its env showed
    ``HTTPS_PROXY None``. The controller builds every segment Job from ``OcpSettings.from_env`` in
    its own pod, and its Deployment set none of the image/index/proxy variables -- so behind a
    mirror, an internal index or a proxy the controller came up (its own install had them) and
    every job pod got the public image, the public index and no proxy. Now the settings ``setup``
    renders are exactly what the controller reads back; and a segment Job built from what it
    read has setup's image, index and proxy."""
    env = controller_env(namespace_objects(given, token="t", wrapper_source=""))
    back = OcpSettings.from_env("ns1", environ=env)
    for field in ("image", "index_url", "https_proxy", "lab_spec"):
        assert getattr(back, field) == getattr(given, field), field
    assert back == given  # and nothing else setup knew is lost on the way
    assert env["LAB_OCP_IMAGE"] == given.image  # always: the resolved one, never left to a default

    job = segment_job(SPEC, 1, 3600, CLOSE, None, back)
    jenv = container_env(job)
    assert job["spec"]["template"]["spec"]["containers"][0]["image"] == given.image
    if given.index_url is None:
        assert not {"LAB_OCP_INDEX_URL", "LAB_OCP_HTTPS_PROXY"} & set(env)
        assert not {"UV_DEFAULT_INDEX", "HTTPS_PROXY", "NO_PROXY"} & set(jenv)
    else:
        assert jenv["UV_DEFAULT_INDEX"] == INDEX
        assert jenv["HTTPS_PROXY"] == PROXY and jenv["NO_PROXY"] == NO_PROXY


class _RecordingEnv(dict[str, str]):
    """An environment that remembers every name read from it."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.read: set[str] = set()

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key: str) -> str:
        self.read.add(key)
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        self.read.add(str(key))
        return super().__contains__(key)


def test_every_setting_the_controller_reads_from_its_env_is_carried_by_setup():
    """Whatever ``OcpSettings.from_env`` reads -- found by watching it read, not from a list the
    code keeps -- the controller's Deployment carries, with the value setup had: a setting added
    later that setup does not render fails here, not on an air-gapped cluster."""
    probe = _RecordingEnv()
    OcpSettings.from_env("ns1", environ=probe)
    read = probe.read
    assert {"LAB_OCP_IMAGE", "LAB_OCP_INDEX_URL", "LAB_OCP_HTTPS_PROXY",
            "LAB_OCP_LAB_SPEC"} <= read  # the watch works

    laptop = _RecordingEnv({name: f"setting-{name.lower()}" for name in read})
    given = OcpSettings.from_env("ns1", environ=laptop)
    env = controller_env(namespace_objects(given, token="t", wrapper_source=""))
    missing = sorted(name for name in read if env.get(name) != laptop[name])
    assert not missing, f"set at setup, not carried to the controller: {missing}"
    assert OcpSettings.from_env("ns1", environ=env) == given


# ------------------------------------------------------------------ C10: LAB_OCP_POD_OVERRIDES

#: Every allowed key, as an operator would give them: a Kueue queue, a time-sliced GPU's product
#: label, a GPU pool's own taint, a priority class, a private registry.
OVERRIDES = {
    "labels": {"kueue.x-k8s.io/queue-name": "gpu-queue", "app.kubernetes.io/part-of": "ml"},
    "annotations": {"team.example.com/owner": "ml research"},
    "nodeSelector": {"node-pool": "gpu"},
    "tolerations": [{"key": "dedicated", "operator": "Equal", "value": "gpu",
                     "effect": "NoSchedule"}],
    "priorityClassName": "research-low",
    "runtimeClassName": "nvidia",
    "schedulerName": "volcano",
    "imagePullSecrets": ["registry-creds", {"name": "mirror-creds"}],
    "gpuProductLabelValues": {"h100": ["NVIDIA-H100-80GB-HBM3-SHARED"]},
}


def _seg(spec=None, overrides=None, settings=S):
    return segment_job(spec or make_spec(), 3, 1800, CLOSE, 5400, settings,
                       **({} if overrides is None else {"overrides": overrides}))


def test_every_allowed_override_lands():
    """C10: each allow-listed key reaches the segment Job / pod: labels and annotations on both
    (merged; the lab's own keys win), nodeSelector merged, tolerations and imagePullSecrets
    appended, the three names set, and the GPU product list replaced for that model."""
    from lab.openshift.objects import parse_pod_overrides

    ov = parse_pod_overrides(json.dumps(OVERRIDES))
    job = _seg(overrides=ov)
    pod_meta, pod = job["spec"]["template"]["metadata"], job["spec"]["template"]["spec"]
    for meta in (job["metadata"], pod_meta):
        assert meta["labels"]["kueue.x-k8s.io/queue-name"] == "gpu-queue"
        assert meta["labels"]["app.kubernetes.io/part-of"] == "ml"
        assert meta["labels"]["lab-job-id"] == JOB
        assert meta["annotations"] == {"team.example.com/owner": "ml research"}
    assert pod["nodeSelector"] == {"node-pool": "gpu"}
    assert pod["tolerations"] == [
        {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"},
        {"key": "dedicated", "operator": "Equal", "value": "gpu", "effect": "NoSchedule"}]
    assert (pod["priorityClassName"], pod["runtimeClassName"], pod["schedulerName"]) == (
        "research-low", "nvidia", "volcano")
    assert pod["imagePullSecrets"] == [{"name": "registry-creds"}, {"name": "mirror-creds"}]
    [term] = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"][
        "nodeSelectorTerms"]
    assert term["matchExpressions"] == [{"key": "nvidia.com/gpu.product", "operator": "In",
                                         "values": ["NVIDIA-H100-80GB-HBM3-SHARED"]}]
    # The same, read from the settings the controller is built with.
    from_settings = _seg(settings=S.model_copy(update={"pod_overrides": json.dumps(OVERRIDES)}))
    assert from_settings == job


def test_a_raw_node_affinity_replaces_the_gpu_affinity_only_on_a_gpu_pod():
    from lab.openshift.objects import parse_pod_overrides

    aff = {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
        {"matchExpressions": [{"key": "gpu.example.com/class", "operator": "In",
                               "values": ["h100"]}]}]}}
    ov = parse_pod_overrides(json.dumps({"nodeAffinity": aff}))
    assert _seg(overrides=ov)["spec"]["template"]["spec"]["affinity"] == {"nodeAffinity": aff}
    cpu = _seg(make_spec(gpu=GpuChoice("CPU", (), 0)), overrides=ov)
    assert "affinity" not in cpu["spec"]["template"]["spec"]
    # gpuProductLabelValues for another model leaves this one's affinity alone
    other = parse_pod_overrides(json.dumps({"gpuProductLabelValues": {"A100": ["X-A100"]}}))
    assert _seg(overrides=other) == _seg()


@pytest.mark.parametrize("ov", [
    OVERRIDES,
    {"nodeAffinity": {"preferredDuringSchedulingIgnoredDuringExecution": []}},
    {"labels": {"activeDeadlineSeconds": "1"}, "tolerations": []},
])
def test_window_close_fields_are_unchanged_under_any_override(ov):
    """What bounds a segment by the close, and what the pod runs, is never overridable."""
    from lab.openshift.objects import parse_pod_overrides

    plain, over = _seg(), _seg(overrides=parse_pod_overrides(json.dumps(ov)))
    for key in ("activeDeadlineSeconds", "backoffLimit", "ttlSecondsAfterFinished"):
        assert over["spec"][key] == plain["spec"][key]
    p0, p1 = plain["spec"]["template"]["spec"], over["spec"]["template"]["spec"]
    for key in ("activeDeadlineSeconds", "terminationGracePeriodSeconds", "restartPolicy",
                "automountServiceAccountToken", "containers", "volumes"):
        assert p1[key] == p0[key], key
    assert "serviceAccountName" not in p1 and "securityContext" not in p1


@pytest.mark.parametrize("key", [
    "activeDeadlineSeconds", "terminationGracePeriodSeconds", "restartPolicy", "backoffLimit",
    "containers", "command", "resources", "env", "volumes", "securityContext",
    "serviceAccount", "serviceAccountName", "affinity", "hostNetwork",
])
def test_a_key_outside_the_allow_list_is_refused_naming_the_allowed_ones(key):
    from lab.openshift.objects import POD_OVERRIDE_KEYS, parse_pod_overrides

    with pytest.raises(ValueError) as err:
        parse_pod_overrides(json.dumps({"labels": {"a": "b"}, key: 1}))
    text = str(err.value)
    assert f"cannot set {key!r}" in text
    assert "the allowed keys are " + ", ".join(POD_OVERRIDE_KEYS) in text


@pytest.mark.parametrize("text, said", [
    ("{not json", "is not JSON"),
    ("[1, 2]", "must be a JSON object"),
    ('{"labels": {"a": 1}}', "not a valid label value"),
    ('{"labels": {"bad key!": "x"}}', "not a valid label/annotation key"),
    ('{"labels": {"a": "' + "x" * 64 + '"}}', "not a valid label value"),
    ('{"annotations": {"a": 1}}', "must be a string"),
    ('{"nodeSelector": ["a"]}', "must be an object"),
    ('{"tolerations": {"key": "a"}}', "must be a list"),
    ('{"tolerations": [{"key": "a", "operator": "In"}]}', "operator is Equal or Exists"),
    ('{"tolerations": [{"key": "a", "effect": "Never"}]}', "effect is NoSchedule"),
    ('{"tolerations": [{"key": "a", "nodeName": "x"}]}', "each toleration is an object"),
    ('{"tolerations": [{"key": "a", "tolerationSeconds": "5"}]}', "whole number"),
    ('{"priorityClassName": "Not_A_Name"}', "DNS-1123"),
    ('{"imagePullSecrets": [{"name": "a", "x": 1}]}', "DNS-1123"),
    ('{"gpuProductLabelValues": {"H100": []}}', "non-empty list"),
    ('{"gpuProductLabelValues": {"H100": "NVIDIA-H100"}}', "non-empty list"),
    ('{"nodeAffinity": {"nodeSelectorTerms": []}}', "NodeAffinity object"),
    ('{"gpuProductLabelValues": {"H100": ["x"]}, "nodeAffinity": '
     '{"requiredDuringSchedulingIgnoredDuringExecution": {}}}', "not both"),
])
def test_a_malformed_override_is_refused(text, said):
    from lab.openshift.objects import parse_pod_overrides

    with pytest.raises(ValueError, match=said):
        parse_pod_overrides(text)


@pytest.mark.parametrize("where", ["labels", "annotations"])
@pytest.mark.parametrize("key", [
    "job-name", "controller-uid", "batch.kubernetes.io/job-name",
    "batch.kubernetes.io/controller-uid", "kubernetes.io/metadata.name", "k8s.io/x",
    "node.kubernetes.io/instance-type", "sub.k8s.io/x", "lab-job-id", "lab-project",
])
def test_a_key_kubernetes_or_the_lab_owns_is_refused(where, key):
    """m-1: a pod template whose ``job-name``/``controller-uid`` differs from the Job's is
    refused by the API server -- every segment Job would be (and every job fail). The reserved
    prefixes and the lab's own ``lab-*`` are refused with them, naming what is fine instead."""
    from lab.openshift.objects import parse_pod_overrides

    with pytest.raises(ValueError, match="is not ours to set") as err:
        parse_pod_overrides(json.dumps({where: {key: "x"}}))
    assert "kueue.x-k8s.io/queue-name" in str(err.value) and key in str(err.value)


@pytest.mark.parametrize("key", [
    "kueue.x-k8s.io/queue-name", "app.kubernetes.io/part-of", "example.com/team",
    "cluster-autoscaler.kubernetes.io/safe-to-evict", "team", "x-k8s.io/y", "notkubernetes.io/z",
])
def test_a_key_nobody_else_owns_is_allowed(key):
    from lab.openshift.objects import parse_pod_overrides

    assert parse_pod_overrides(json.dumps({"labels": {key: "x"}}))["labels"] == {key: "x"}
    # a nodeSelector may select on the reserved prefixes: it only reads them
    sel = {"node.kubernetes.io/instance-type": "g5.xlarge"}
    assert parse_pod_overrides(json.dumps({"nodeSelector": sel}))["nodeSelector"] == sel


def test_the_lab_own_labels_win_a_merge_even_unvalidated():
    """The merge itself still lets the lab's keys win, for a value setup never saw."""
    job = _seg(overrides={"labels": {"lab-job-id": "forged"}})
    assert job["metadata"]["labels"]["lab-job-id"] == JOB
    assert job["spec"]["template"]["metadata"]["labels"]["lab-job-id"] == JOB


def test_no_overrides_is_the_lab_job_unchanged():
    from lab.openshift.objects import parse_pod_overrides

    assert parse_pod_overrides(None) == parse_pod_overrides("  ") == parse_pod_overrides("{}") == {}
    assert _seg(overrides={}) == _seg()


# ------------------------------------------------------------------ D13: LAB_OCP_CA_BUNDLE_CONFIGMAP


def test_a_ca_bundle_reaches_the_controller_and_every_segment_pod():
    """D13: behind a TLS-intercepting proxy neither the controller's install nor a job's
    ``uv sync`` could verify a certificate. The named ConfigMap's ``ca-bundle.crt`` is mounted
    read-only at /lab-ca in both, and the env TLS clients read points at it."""
    ca = S.model_copy(update={"ca_bundle_configmap": "trusted-ca"})
    want_env = {"SSL_CERT_FILE": "/lab-ca/ca-bundle.crt",
                "REQUESTS_CA_BUNDLE": "/lab-ca/ca-bundle.crt",
                "GIT_SSL_CAINFO": "/lab-ca/ca-bundle.crt", "UV_NATIVE_TLS": "true"}
    # optional (m-5): a ConfigMap deleted after setup must not hang every pod in
    # ContainerCreating -- TLS then fails loudly and the controller says why
    volume = {"name": "lab-ca", "configMap": {
        "name": "trusted-ca", "items": [{"key": "ca-bundle.crt", "path": "ca-bundle.crt"}],
        "optional": True}}
    mount = {"name": "lab-ca", "mountPath": "/lab-ca", "readOnly": True}
    pod = segment_job(make_spec(), 1, 60, CLOSE, None, ca)["spec"]["template"]["spec"]
    [run] = pod["containers"]
    env = {e["name"]: e.get("value") for e in run["env"]}
    assert {k: env[k] for k in want_env} == want_env
    assert volume in pod["volumes"] and mount in run["volumeMounts"]
    dep = next(o for o in namespace_objects(ca, token="t", wrapper_source="")
               if o["kind"] == "Deployment")
    dpod = dep["spec"]["template"]["spec"]
    [ctrl] = dpod["containers"]
    cenv = {e["name"]: e.get("value") for e in ctrl["env"]}
    assert {k: cenv[k] for k in want_env} == want_env
    assert cenv["LAB_OCP_CA_BUNDLE_CONFIGMAP"] == "trusted-ca"  # read back by the controller
    assert volume in dpod["volumes"] and mount in ctrl["volumeMounts"]
    # unset: none of it
    plain = segment_job(make_spec(), 1, 60, CLOSE, None, S)["spec"]["template"]["spec"]
    assert not {e["name"] for e in plain["containers"][0]["env"]} & set(want_env)
    assert all(v["name"] != "lab-ca" for v in plain["volumes"])
    with pytest.raises(ValueError, match="reserved"):
        parse_mount("p:/lab-ca")
