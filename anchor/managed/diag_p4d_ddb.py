import time,uuid,boto3
from botocore.config import Config
from concurrent.futures import ThreadPoolExecutor
d=boto3.client('dynamodb',region_name='us-east-1',config=Config(retries={'mode':'standard','max_attempts':1},max_pool_connections=64))
T='agentorch-managed'
def one(_):
    k={'pk':{'S':'diag-'+uuid.uuid4().hex}}; ttl={'N':str(int(time.time())+3600)}; out=[]
    for i in range(4):
        t=time.time(); d.update_item(TableName=T,Key=k,UpdateExpression='SET #f=:v,#t=:t',ExpressionAttributeNames={'#f':'f%d'%i,'#t':'ttl'},ExpressionAttributeValues={':v':{'S':'x'*300},':t':ttl}); out.append(('put',time.time()-t))
        t=time.time(); d.get_item(TableName=T,Key=k,ConsistentRead=True); out.append(('get',time.time()-t))
    return out
for w in (1,8,1,8):
    t0=time.time()
    with ThreadPoolExecutor(w) as p: r=[x for o in p.map(one,range(16)) for x in o]
    for kind in ('put','get'):
        xs=sorted(v for k,v in r if k==kind); print(w,kind,len(xs),'p50 %.3f max %.3f'%(xs[len(xs)//2],xs[-1]))
    print(w,'wall %.2f'%(time.time()-t0),flush=True)
