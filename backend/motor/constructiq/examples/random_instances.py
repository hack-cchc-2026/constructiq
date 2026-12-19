"""Generador reproducible de instancias pequenas (validacion matematica y propiedades)."""
from __future__ import annotations

import random
from datetime import datetime

from constructiq.domain.models import (
    Activity, CalendarSpec, ExecutionMode, Precedence, Project, Resource, ResourceUsage, TimeBasis,
)


def random_project(seed: int, n: int = 6, n_res: int = 2, continuous: bool = True, multimode: bool = False,
                   physical_prob: float = 0.0) -> Project:
    rng = random.Random(seed)
    res = [Resource(id=f"R{k}", capacity=rng.randint(1, 3)) for k in range(n_res)]
    acts = []
    for i in range(n):
        physical = rng.random() < physical_prob
        modes = []
        for k in range(2 if multimode and not physical else 1):
            d = rng.randint(1, 6)
            usages = [] if physical else [ResourceUsage(resource_id=r.id, quantity=rng.randint(1, r.capacity))
                                          for r in res if rng.random() < 0.6]
            modes.append(ExecutionMode(id=f"m{k}", duration_h=d, resources=usages,
                                       incremental_cost_clp=0 if k == 0 else rng.randint(1, 5) * 1000))
        acts.append(Activity(id=f"a{i}", modes=modes, time_basis=TimeBasis.PHYSICAL if physical else TimeBasis.LABOR))
    prec = []
    for j in range(1, n):
        for i in range(j):
            if rng.random() < 0.25:
                prec.append(Precedence(pred=f"a{i}", succ=f"a{j}", lag_h=rng.choice([0, 0, 1, 2])))
    cal = CalendarSpec.always() if continuous else CalendarSpec()
    return Project(id=f"rnd{seed}", name="aleatorio", start=datetime(2027, 3, 1, 8), calendar=cal,
                   activities=acts, precedences=prec, resources=res, metadata={"synthetic": True})
