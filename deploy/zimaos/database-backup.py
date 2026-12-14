#!/usr/bin/env python3
"""Root-only, no published ports; source credentials never enter reports."""
import os, sys, pathlib, subprocess, json, datetime, hashlib, fcntl, importlib.util, urllib.parse, secrets, time, shutil
os.umask(0o077)
ROOT=pathlib.Path('/DATA/AppData/finance-control')
BACKUPS=ROOT/'database-backups'
PG='postgres:17.10-alpine3.23@sha256:8189a1f6e40904781fc9e2612687877791d21679866db58b1de996b31fc312e4'
BACKUPS.mkdir(mode=0o700,exist_ok=True)
lock=(BACKUPS/'.lock').open('a'); fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
target=BACKUPS/stamp; target.mkdir(mode=0o700)
def run(args,inp=None,env=None,timeout=180):
    p=subprocess.run(args,input=inp,capture_output=True,env=env,timeout=timeout)
    if p.returncode:
        (target/'failure.private.log').write_bytes(p.stdout+p.stderr)
        raise RuntimeError('backup failed at '+args[0]+'; diagnostic private')
    return p.stdout
def parts(value):
    result={}; current=''; quote=None; i=0
    while i<len(value):
        c=value[i]
        if quote:
            if c==quote:
                if i+1<len(value) and value[i+1]==quote: current+=c; i+=1
                else: quote=None
            else: current+=c
        elif c in "'\"" and '=' in current and not current.split('=',1)[1].strip(): quote=c
        elif c==';':
            if '=' in current:
                k,v=current.split('=',1); result[k.strip().lower()]=v.strip()
            current=''
        else: current+=c
        i+=1
    if quote: raise ValueError('unterminated connection value')
    if '=' in current:
        k,v=current.split('=',1); result[k.strip().lower()]=v.strip()
    return result
spec=importlib.util.spec_from_file_location('backup_integrity',ROOT/'deploy/zimaos/verify-neon-restore.py')
verifier=importlib.util.module_from_spec(spec); spec.loader.exec_module(verifier)
compose=['docker','compose','--env-file',str(ROOT/'.env.zimaos'),'-f',str(ROOT/'compose.zimaos.yml')]
report={'created_at_utc':stamp,'scope':'three_databases_only','verified':False,'databases':{},'retention_deleted':0}
verify_id=None
try:
    admin=secrets.token_urlsafe(32)
    verify_env=dict(os.environ,POSTGRES_PASSWORD=admin)
    verify_id=run(['docker','run','--detach','--name','fc-dbverify-'+stamp.lower(),'--network','none','--memory','512m','--cpus','1','--env','POSTGRES_PASSWORD','--tmpfs','/var/lib/postgresql/data:rw,nosuid,nodev,size=512m',PG],env=verify_env).decode().strip()
    for _ in range(40):
        p=subprocess.run(['docker','exec',verify_id,'pg_isready','-U','postgres'],capture_output=True)
        if p.returncode==0: break
        time.sleep(0.5)
    else: raise RuntimeError('verification postgres unavailable')
    for name,service in [('bff','bff'),('finance','finance-service'),('debt','debt-service')]:
        cid=run(compose+['ps','-q',service]).decode().strip()
        c=json.loads(run(['docker','inspect',cid]))[0]
        e=dict(x.split('=',1) for x in c['Config']['Env'])
        if name=='finance':
            u=urllib.parse.urlsplit(e['SPRING_DATASOURCE_URL'].removeprefix('jdbc:'))
            host,port,db,user,pwd=u.hostname,u.port or 5432,u.path.lstrip('/'),e['SPRING_DATASOURCE_USERNAME'],e['SPRING_DATASOURCE_PASSWORD']
        else:
            p=parts(e['ConnectionStrings__BffDatabase' if name=='bff' else 'ConnectionStrings__DebtDatabase'])
            host,port,db,user,pwd=p['host'],p.get('port','5432'),p['database'],p.get('username',p.get('user id')),p['password']
        # Share only the app's network namespace, allowing Docker DNS without a host port.
        client_env=dict(os.environ,PGPASSWORD=pwd,PGSSLMODE='require' if host.endswith('.neon.tech') else 'prefer')
        dump=run(['docker','run','--rm','--network','container:'+cid,'--read-only','--memory','256m','--env','PGPASSWORD','--env','PGSSLMODE',PG,'pg_dump','-h',host,'-p',str(port),'-U',user,'-d',db,'--no-owner','--no-acl'],env=client_env)
        path=target/(name+'.sql'); path.write_bytes(dump)
        portable,removed=verifier.parser.sanitize(dump.decode())
        run(['docker','exec',verify_id,'createdb','-U','postgres',name])
        run(['docker','exec','-i',verify_id,'psql','-U','postgres','-d',name,'-v','ON_ERROR_STOP=1'],inp=portable.encode())
        restored=run(['docker','exec',verify_id,'pg_dump','-U','postgres','-d',name,'--data-only','--no-owner','--no-acl']).decode()
        expected=verifier.fingerprint(portable)
        if expected!=verifier.fingerprint(restored): raise RuntimeError('data/sequences mismatch: '+name)
        report['databases'][name]={'bytes':len(dump),'sha256':hashlib.sha256(dump).hexdigest(),'tables':len(expected['tables']),'rows':sum(t['rows'] for t in expected['tables'].values()),'sequences':len(expected['sequences']),'restore_integrity':'ok','source_type':'neon' if host.endswith('.neon.tech') else 'local-or-other'}
    (target/'SHA256SUMS').write_text(''.join(v['sha256']+'  '+k+'.sql\n' for k,v in report['databases'].items()))
    report['verified']=True
    report['verified_at_utc']=datetime.datetime.now(datetime.timezone.utc).isoformat()
    (target/'COMPLETE').touch(); (target/'VERIFIED').touch()
    link=BACKUPS/('.latest-'+stamp); link.symlink_to(stamp); os.replace(link,BACKUPS/'latest')
    sets=sorted(p for p in BACKUPS.iterdir() if p.is_dir() and not p.is_symlink() and (p/'VERIFIED').exists())
    keep=set(sets[-8:])
    for period,count in [('daily',7),('weekly',4),('monthly',3)]:
        buckets={}
        for p in sets:
            instant=datetime.datetime.strptime(p.name,'%Y%m%dT%H%M%SZ').replace(tzinfo=datetime.timezone.utc)
            if period=='daily': key=instant.strftime('%Y%m%d')
            elif period=='weekly': key=instant.strftime('%G-W%V')
            else: key=instant.strftime('%Y%m')
            buckets[key]=p
        keep.update(sorted(buckets.values())[-count:])
    deleted=[]
    report['retention']={'policy':'8 intraday + 7 daily + 4 weekly + 3 monthly','sets_total':len(sets),'selected_keep':len(keep),'pruning_enabled':True,'deleted_sets':deleted}
    for old in sets:
        if old in keep: continue
        if old.is_symlink() or old.resolve().parent!=BACKUPS.resolve() or not (old/'VERIFIED').is_file():
            raise RuntimeError('retention candidate failed safety checks')
        shutil.rmtree(old)
        deleted.append(old.name)
        report['retention_deleted']=len(deleted)
except Exception as error:
    report['failure']=str(error)
finally:
    if verify_id:
        stopped=subprocess.run(['docker','stop','--time','10',verify_id],capture_output=True)
        if stopped.returncode==0: subprocess.run(['docker','rm',verify_id],capture_output=True)
    (target/'report.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
if not report['verified'] or report.get('failure'): raise SystemExit(1)
