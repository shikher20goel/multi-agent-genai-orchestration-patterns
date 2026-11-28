import time, collections
from anchor.factorial import harness as H, managed as M
from concurrent.futures import ThreadPoolExecutor
svc = M.Services('us-east-1'); T = collections.defaultdict(list)
for name in ('update_item', 'get_item'):
    f = getattr(svc.ddb, name)
    def w(*a, _f=f, _n=name, **k):
        t = time.time(); r = _f(*a, **k); T[_n].append(time.time() - t); return r
    setattr(svc.ddb, name, w)
M.register('us-east-1', svc)
model = H.LiveConverse('us-east-1'); inv = model.invoke
def winv(*a, **k):
    t = time.time(); r = inv(*a, **k); T['model'].append(time.time() - t); return r
model.invoke = winv
env = H.Env(model=model, model_id='us.amazon.nova-micro-v1:0'); tasks = H.build_tasks(seed=42)
for c in (1, 8, 8):
    T.clear(); t0 = time.time()
    with ThreadPoolExecutor(c) as pool:
        fs = [H.submit('P4d', pool, env, tasks[i % len(tasks)]) for i in range(16)]
        for f in fs: f.result()
    print(c, 'wall %.1f' % (time.time() - t0), {k: (len(v), round(sorted(v)[len(v) // 2], 3), round(max(v), 2), round(sum(v), 1), sum(x > 0.9 for x in v)) for k, v in T.items()}, flush=True)
