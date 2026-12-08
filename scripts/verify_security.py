"""Exercise real account security and audit APIs in an isolated restored database."""
import hashlib
import json
import secrets
import socket
import subprocess
import sys
import time

import httpx
from sqlalchemy.engine import make_url

from backend.config import PROJECT_ROOT, settings
from backend.db import SessionLocal
from backend.models import User
from backend.auth import hasher
from backend.schema import migrate_database
from backend.worker import run_once


def main():
    cfg = settings()
    if not (make_url(cfg.database_url).database or "").startswith("contracts_restore_"):
        raise RuntimeError("仅允许在隔离恢复库验证")
    if not cfg.milvus_collection.startswith("contract_knowledge_restore_"):
        raise RuntimeError("仅允许使用隔离向量集合")
    migrate_database()
    tenant = "security-" + secrets.token_hex(4)
    password, new_password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    with SessionLocal.begin() as db:
        admin = User(tenant_id=tenant, email="admin@security.local", role="admin", password_hash=hasher.hash(password))
        foreign = User(tenant_id=tenant+"-b", email="admin@security.local", role="admin", password_hash=hasher.hash(password))
        db.add_all([admin, foreign])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    output = PROJECT_ROOT / "restore_checks" / f"{tenant}.json"
    with output.with_suffix('.log').open('wb') as log:
        process = subprocess.Popen([sys.executable,'-m','uvicorn','backend.main:app','--host','127.0.0.1','--port',str(port)],cwd=PROJECT_ROOT,stdout=log,stderr=log)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}",timeout=150,trust_env=False) as client:
                for _ in range(100):
                    if process.poll() is not None: raise RuntimeError("API 启动失败")
                    try:
                        if client.get('/api/health').status_code==200: break
                    except httpx.HTTPError: pass
                    time.sleep(.3)
                else: raise RuntimeError("API 启动超时")
                def ok(method,path,headers=None,**kwargs):
                    response=client.request(method,path,headers=headers,**kwargs)
                    response.raise_for_status()
                    return response.json()
                def login(email,secret=password,tenant_id=tenant):
                    return client.post('/api/auth/login',json={'tenant_id':tenant_id,'email':email,'password':secret})
                def auth(response):
                    response.raise_for_status()
                    return {'Authorization':'Bearer '+response.json()['token']}
                ah=auth(login('admin@security.local'))
                fh=auth(login('admin@security.local',tenant_id=tenant+'-b'))
                accounts={}
                for role in ('legal','business'):
                    accounts[role]=ok('POST','/api/users',ah,json={'email':role+'@security.local','password':password,'role':role})['id']
                bh=auth(login('business@security.local'))
                lh=auth(login('legal@security.local'))
                assert client.get('/api/security/audit',headers=bh).status_code==403
                sample=PROJECT_ROOT/'samples'/'采购设备合同_测试样本.docx'
                upload=ok('POST','/api/contracts',bh,data={'title':'审计真实验证','party':'采购方','reviewer_id':accounts['legal']},files={'file':(sample.name,sample.read_bytes())})
                assert run_once()
                review=ok('GET',f"/api/reviews/{upload['review_id']}",lh)
                assert review['status']=='pending_legal' and review['findings']
                for finding in review['findings']:
                    ok('PUT',f"/api/reviews/{review['id']}/findings/{finding['id']}",lh,json={
                        'severity':finding['severity'],'status':'confirmed','reason':finding['reason'],
                        'suggestion':finding['suggestion'],'reviewer_note':'隔离验证，仅验证复核流程'})
                ok('POST',f"/api/reviews/{review['id']}/publish",lh)
                file=client.get(f"/api/contracts/{upload['contract_id']}/file",headers=bh)
                file.raise_for_status()
                assert hashlib.sha256(file.content).digest()==hashlib.sha256(sample.read_bytes()).digest()
                # Exercise indexing and deactivation with a local sample, not a simulated index.
                doc=ok('POST','/api/knowledge',ah,data={'title':'隔离验证材料','kind':'template','version':'test-1'},files={'file':(sample.name,sample.read_bytes())})
                ok('POST',f"/api/knowledge/{doc['id']}/deactivate",ah)
                endpoint=f"/api/security/users/{accounts['business']}/active"
                assert client.patch(endpoint,headers=fh,json={'active':False}).status_code==404
                ok('PATCH',endpoint,ah,json={'active':False})
                assert client.get('/api/reviews',headers=bh).status_code==401
                ok('PATCH',endpoint,ah,json={'active':True})
                assert client.get('/api/reviews',headers=bh).status_code==401
                bh=auth(login('business@security.local'))
                ok('POST','/api/auth/password',bh,json={'current_password':password,'new_password':new_password})
                assert client.get('/api/reviews',headers=bh).status_code==401
                assert login('business@security.local').status_code==401
                auth(login('business@security.local',new_password))
                for _ in range(5):
                    assert login('legal@security.local','incorrect-secret').status_code==401
                blocked=login('legal@security.local')
                assert blocked.status_code==429 and 'retry-after' in blocked.headers
                events=ok('GET','/api/security/audit?limit=100',ah)
                encoded=json.dumps(events)
                assert password not in encoded and new_password not in encoded and 'incorrect-secret' not in encoded
                assert bh['Authorization'] not in encoded
                actions={item['action'] for item in events['items']}
                required={'user.created','contract.uploaded','contract.downloaded','finding.reviewed','report.published',
                    'knowledge.uploaded','knowledge.deactivated','password.changed','user.disabled','user.enabled','login.blocked','access.denied'}
                assert required<=actions,required-actions
                assert not any(e['action']=='password.changed' for e in ok('GET','/api/security/audit',fh)['items'])
                result={'real_http':True,'real_postgresql':True,'real_model':cfg.model_name,'tenant':tenant,
                    'findings':len(review['findings']),'audit_actions_verified':sorted(required),
                    'password_revocation':True,'disable_reenable_revocation':True,'cross_tenant_denied':True,
                    'login_limit_status':blocked.status_code,'sensitive_values_absent':True}
                output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
                print(json.dumps(result,ensure_ascii=False))
                print('audit:',output)
        finally:
            process.terminate()
            process.wait(timeout=15)


if __name__=='__main__':
    main()
