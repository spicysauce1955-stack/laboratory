"""Stress fixture for the H100 drill (Tier 3): a small torch model on the GPU that checkpoints
every ``ckpt_every_s`` seconds and honours the window the ``lab.experiment`` way (as
example_checkpoint.py does).

Overrides (``key=value``, all optional): steps=1000000 ckpt_every_s=60 hidden=4096 batch=256
device=cuda uncooperative=0. The lines the stress runner reads (rank 0 only):

    gpu_train boot wall=<epoch s>                first line, before torch is imported (H2)
    gpu_train torch imported in <s> s
    gpu_train start step=<n> resume=<True|False>
    gpu_train step=<n> loss=<x>                  every 50 steps (also the metric ``step``)
    gpu_train saved step=<n> in <s> s            every checkpoint: temp file + os.replace

Checkpoints are time-based -- every ``ckpt_every_s`` seconds of training, and always when the stop
is requested -- never every N steps: an H100 runs hundreds of steps of the default ~268 MB model a
second, and a per-step cadence would stream about a terabyte a job onto the shared volume.

``uncooperative=1`` holds the GPU, ignores SIGTERM and the stop file and never saves (H5).

Under torchrun (``WORLD_SIZE`` > 1) it trains with DDP over NCCL. A pause is agreed by every rank
(an all-reduce of the stop flag, so no rank leaves a collective early); rank 0 saves, leaves
``<checkpoint>/.paused`` and every rank exits 0 -- torchrun reports a worker's exit 75 as its own
failure, so the job's command maps the marker back to 75 (see the runner's ``DDP_CMD``).

Needs torch: the scratch project's dependency, never the lab's.
"""

from __future__ import annotations

import os
import signal
import sys
import time

print(f"gpu_train boot wall={time.time():.3f}", flush=True)
_T0 = time.monotonic()

import torch  # noqa: E402  (after the boot line: H2 times the import on its own)
import torch.distributed as dist  # noqa: E402
from torch.nn.parallel import DistributedDataParallel  # noqa: E402

from lab.experiment import (  # noqa: E402
    checkpoint_dir,
    exit_paused,
    get_overrides,
    is_resume,
    stop_requested,
)
from lab.metrics import log_metric  # noqa: E402

KNOWN = {"steps", "ckpt_every_s", "hidden", "batch", "device", "uncooperative"}


def main(argv: list[str]) -> None:
    cfg = get_overrides(KNOWN, argv=argv)
    steps = int(cfg.get("steps", 1_000_000))
    every_s = max(1.0, float(cfg.get("ckpt_every_s", 60)))
    hidden, batch = int(cfg.get("hidden", 4096)), int(cfg.get("batch", 256))
    uncooperative = cfg.get("uncooperative", "0") == "1"
    world = int(os.environ.get("WORLD_SIZE", "1"))
    rank, local = int(os.environ.get("RANK", "0")), int(os.environ.get("LOCAL_RANK", "0"))
    if world > 1:
        dist.init_process_group("nccl")
        torch.cuda.set_device(local)
        device = torch.device("cuda", local)
    else:
        device = torch.device(cfg.get("device", "cuda"))

    def say(text: str) -> None:
        if rank == 0:
            print(text, flush=True)

    say(f"gpu_train torch imported in {time.monotonic() - _T0:.1f} s")
    if uncooperative:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    torch.manual_seed(0)
    layers: list[torch.nn.Module] = []
    for _ in range(4):
        layers += [torch.nn.Linear(hidden, hidden), torch.nn.ReLU()]
    model = torch.nn.Sequential(*layers).to(device)
    opt = torch.optim.SGD(model.parameters(), lr=1e-3)
    ckpt = checkpoint_dir() / "model.pt"
    step = 0
    if is_resume() and ckpt.exists() and not uncooperative:
        state = torch.load(ckpt, map_location=device)
        model.load_state_dict(state["model"])
        opt.load_state_dict(state["opt"])
        step = int(state["step"])
    net = DistributedDataParallel(model, device_ids=[local]) if world > 1 else model
    say(f"gpu_train start step={step} resume={is_resume()}")

    def save(at: int) -> None:
        if rank != 0 or uncooperative:
            return
        t = time.monotonic()
        tmp = ckpt.with_name(".model.pt.tmp")
        torch.save({"model": model.state_dict(), "opt": opt.state_dict(), "step": at}, tmp)
        os.replace(tmp, ckpt)  # the old checkpoint stays whole until this
        say(f"gpu_train saved step={at} in {time.monotonic() - t:.1f} s")

    def stop_now() -> bool:
        if uncooperative:
            return False
        if world == 1:
            return stop_requested()
        flag = torch.tensor([1 if stop_requested() else 0], device=device)
        dist.all_reduce(flag, op=dist.ReduceOp.MAX)
        return bool(flag.item())

    last_save = time.monotonic()
    while step < steps:
        if stop_now():
            save(step)
            if world == 1:
                exit_paused()
            if rank == 0:
                (checkpoint_dir() / ".paused").touch()
            dist.barrier()
            dist.destroy_process_group()
            sys.exit(0)
        x = torch.randn(batch, hidden, device=device)
        loss = ((net(x) - x) ** 2).mean()
        opt.zero_grad(set_to_none=True)
        loss.backward()
        opt.step()
        step += 1
        if step % 50 == 0:
            value = float(loss.item())
            if rank == 0:
                log_metric("step", step, step)
                log_metric("loss", value, step)
            say(f"gpu_train step={step} loss={value:.4f}")
        if time.monotonic() - last_save >= every_s:
            save(step)
            last_save = time.monotonic()
    save(step)
    say(f"gpu_train done step={step}")
    if world > 1:
        dist.destroy_process_group()


if __name__ == "__main__":
    main(sys.argv[1:])
