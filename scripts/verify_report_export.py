"""Verify real Word downloads, stored report content and authorization in a restore copy."""
import hashlib
from io import BytesIO
import json
import secrets
import socket
import subprocess
import sys
import time

import httpx
from docx import Document
from sqlalchemy import select
from sqlalchemy.engine import make_url

from backend.auth import hasher
from backend.config import PROJECT_ROOT, settings
from backend.db import SessionLocal
from backend.models import User, AuditEvent
from backend.worker import run_once


def main():
    cfg=settings()
    if not (make_url(cfg.database_url).database or '').startswith('contracts_restore_') or not cfg.milvus_collection.startswith('contract_knowledge_restore_'):
        raise RuntimeError('仅允许在隔离恢复数据库和向量集合运行')
    stamp=secrets.token_hex(4);password=secrets.token_urlsafe(24)
    root=PROJECT_ROOT/'restore_checks'/('export-'+stamp);root.mkdir()
    with SessionLocal.begin() as db:
        db.add_all([User(tenant_id=t,email='export-'+stamp+'@test.local',role='admin',password_hash=hasher.hash(password)) for t in ('default','export-'+stamp)])
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    with (root/'api.log').open('wb') as log:
        api=subprocess.Popen([sys.executable,'-m','uvicorn','backend.main:app','--host','127.0.0.1','--port',str(port)],cwd=PROJECT_ROOT,stdout=log,stderr=log)
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}',trust_env=False,timeout=150) as c:
                for _ in range(100):
                    if api.poll() is not None: raise RuntimeError('验证接口启动失败')
                    try:
                        if c.get('/api/health').status_code==200: break
                    except httpx.HTTPError: pass
                    time.sleep(.2)
                else: raise TimeoutError('接口启动超时')
                def request(method,path,headers=None,**kwargs):
                    r=c.request(method,path,headers=headers,**kwargs);r.raise_for_status();return r.json()
                def login(email,tenant='default'):
                    return {'Authorization':'Bearer '+request('POST','/api/auth/login',json={'tenant_id':tenant,'email':email,'password':password})['token']}
                admin=login('export-'+stamp+'@test.local')
                foreign=login('export-'+stamp+'@test.local','export-'+stamp)
                results=[]
                def download(rid,headers,label):
                    report=request('GET','/api/reviews/'+rid,headers)
                    r=c.get('/api/reviews/'+rid+'/export.docx',headers=headers);r.raise_for_status()
                    doc=Document(BytesIO(r.content));paragraphs=[p.text for p in doc.paragraphs];text='\n'.join(paragraphs)
                    for f in report['findings']+report['rejected_findings']:
                        for key in ('reason','suggestion','reviewer_note','quote'):
                            if f.get(key): assert f[key] in text,(key,f['id'])
                        for source in f['evidence']:
                            for key in ('title','version','locator','text'):
                                assert source[key] in text,(key,source['document_id'])
                    assert doc.tables[0].cell(1,0).text==str(report['risk_counts']['high'])
                    target=root/(label+'.docx');target.write_bytes(r.content)
                    checksum=hashlib.sha256(r.content).hexdigest()
                    with SessionLocal() as db:
                        event=db.scalar(select(AuditEvent).where(AuditEvent.target_id==rid,AuditEvent.action=='report.exported').order_by(AuditEvent.created_at.desc()))
                        assert event.details['sha256']==checksum
                    results.append({'label':label,'review_id':rid,'file':str(target),'sha256':checksum,'risk_counts':report['risk_counts'],
                        'findings':len(report['findings']),'rejected':len(report['rejected_findings']),'exact_saved_content':True})
                reviews=request('GET','/api/reviews',admin)
                for title in ('采购设备合同','产品销售合同'):
                    r=next(x for x in reviews if x['title']==title and x['status']=='published')
                    download(r['id'],admin,title)
                    assert c.get('/api/reviews/'+r['id']+'/export.docx',headers=foreign).status_code==404
                people={}
                for role in ('business','legal','other'):
                    email=role+'-'+stamp+'@test.local'
                    people[role]=request('POST','/api/users',admin,json={'email':email,'password':password,'role':'business' if role=='other' else role})
                    people[role]['headers']=login(email)
                sample=PROJECT_ROOT/'samples'/'采购设备合同_测试样本.docx'
                uploaded=request('POST','/api/contracts',people['business']['headers'],data={
                    'title':'报告导出验证 长标题 '+('采购合同交付验收付款条款 '*7),'party':'采购方','contract_type':'purchase','reviewer_id':people['legal']['id']},
                    files={'file':(sample.name,sample.read_bytes())})
                path='/api/reviews/'+uploaded['review_id']
                assert c.get(path+'/export.docx',headers=admin).status_code==409
                assert run_once()
                report=request('GET',path,people['legal']['headers']);assert report['status']=='pending_legal'
                assert c.get(path+'/export.docx',headers=people['business']['headers']).status_code==409
                for index,f in enumerate(report['findings']):
                    request('PUT',path+'/findings/'+f['id'],people['legal']['headers'],json={
                        'severity':f['severity'],'status':'rejected' if index==0 else 'modified','reason':f['reason'],
                        'suggestion':f['suggestion'],'reviewer_note':('自动化导出流程检查，非专业法务质量标注。' if index==0 else '长段落分页验证，以下为测试备注。'+('逐项核对交付、付款、验收和引用版本，保留平台记录用于追溯。'*55))})
                request('POST',path+'/publish',people['legal']['headers'])
                for role in ('business','legal','admin'):
                    headers=admin if role=='admin' else people[role]['headers']
                    download(uploaded['review_id'],headers,'长条款报告-'+role)
                assert c.get(path+'/export.docx',headers=people['other']['headers']).status_code==404
                assert c.get(path+'/export.docx',headers=foreign).status_code==404
                assert c.get(path+'/export.docx').status_code in (401,403)
                artifact={'real_http':True,'real_database':True,'real_model_for_new_review':cfg.model_name,'downloads':results,
                    'permissions':{'owner':True,'assigned_legal':True,'tenant_admin':True,'unpublished_denied':True,'unrelated_business_denied':True,'cross_tenant_denied':True,'unauthenticated_denied':True},
                    'automated_review_decisions_are_not_professional_quality_labels':True}
                (root/'verification.json').write_text(json.dumps(artifact,ensure_ascii=False,indent=2),encoding='utf-8')
                print(json.dumps({'downloads':len(results),'real_model_review_and_publish':True,'permissions_passed':True,'output':str(root)},ensure_ascii=False),flush=True)
        finally:
            api.terminate();api.wait(timeout=15)


if __name__=='__main__': main()
