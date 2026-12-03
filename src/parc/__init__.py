"""PARC — Parallel job Resource Controller (simulation & comparison harness).

A dependency-free discrete-event model of a parallel-job resource controller
that must cope with:

* partial scale-out grants from an asynchronous scheduler;
* allocation receipts arriving *after* the job has scaled back down;
* executors that have already claimed data shards versus ones that have not
  started yet;
* revocation strategies that either tear the whole job down or return only
  unused commitments while draining busy executors;
* ownership (fencing-token) validation of late receipts after cancellation;
* concurrent scale up/down and data reshuffling.

The simulation is single-threaded and deterministic per seed; concurrency is
modeled as overlapping asynchronous operations on a virtual clock.
"""

__version__ = "1.0.0"
