"""Light synthetic load for the demo clusters (a few hundred ops/sec each)."""
import os
import random
import threading
import time

from redis.cluster import ClusterNode, RedisCluster

PW = os.environ.get("REDIS_PASSWORD", "")


def run(name, nodes, **kw):
    while True:
        try:
            rc = RedisCluster(startup_nodes=[ClusterNode(h, 6379) for h in nodes], password=PW,
                              decode_responses=True, **kw)
            print(f"{name}: connected", flush=True)
            while True:
                for _ in range(random.randint(20, 80)):
                    k = f"demo:{random.randint(0, 20000)}"
                    r = random.random()
                    if r < 0.55:
                        rc.get(k)
                    elif r < 0.9:
                        rc.set(k, "x" * random.randint(10, 400), ex=random.choice([None, 300, 3600]))
                    else:
                        rc.incr(f"demo:counter:{random.randint(0, 50)}")
                time.sleep(random.uniform(0.05, 0.25))
        except Exception as e:  # noqa: BLE001 - keep going through failovers
            print(f"{name}: {e}; retrying", flush=True)
            time.sleep(2)


threading.Thread(target=run, args=("plain", ["172.28.0.11", "172.28.0.12", "172.28.0.13"]), daemon=True).start()
run("tls", ["172.28.0.21", "172.28.0.22", "172.28.0.23"], ssl=True, ssl_ca_certs="/certs/ca.crt")
