import io
import os
import tempfile
import pytest
from pathlib import Path

ROOT = Path(tempfile.mkdtemp(prefix="contract-review-test-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(ROOT / 'test.db').as_posix()}"
os.environ["JWT_SECRET"] = "test-secret-12345678901234567890123456789012"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "AdminPassword123!"
os.environ["STORAGE_DIR"] = str(ROOT / "storage")
os.environ["MODEL_API_KEY"] = "test-key"

from docx import Document
from fastapi.testclient import TestClient
from backend.main import app
from backend.schema import migrate_database
migrate_database()
import backend.agent as agent
from backend.worker import run_once
from backend.db import SessionLocal
from backend.models import User, Review, Contract, Passage, KnowledgeDocument, KnowledgeChunk
from backend.auth import hasher


def docx_bytes():
    doc = Document()
    for line in ["采购服务合同", "甲方采购服务，乙方按约交付。", "付款：验收后30日内付款。",
                 "交付：乙方应于指定日期交付。", "验收：甲方在十日内验收。",
                 "保密：双方对商业秘密保密。", "违约责任：违约方承担直接损失。",
                 "争议解决：协商不成由签署地法院管辖。"]:
        doc.add_paragraph(line)
    out = io.BytesIO(); doc.save(out); return out.getvalue()


def fake_json(system, message):
    if "要素" in system or "信息提取" in system:
        return {"parties": "甲乙双方", "subject": "采购服务", "amount": "", "term": "", "contract_type": "服务合同"}
    import json
    passages = json.loads(message)["passages"]
    target = next(p for p in passages if "付款：" in p["text"])
    return {"findings": [{"category": "付款", "severity": "medium", "passage_id": target["id"],
                           "quote": "验收后30日内付款", "reason": "建议明确付款触发条件",
                           "suggestion": "明确验收书面确认日", "evidence_chunk_ids": []}]}


def auth(client, email, password):
    result = client.post("/api/auth/login", json={"email": email, "password": password})
    assert result.status_code == 200, result.text
    return {"Authorization": "Bearer " + result.json()["token"]}


def test_review_human_approval_and_access(monkeypatch):
    monkeypatch.setattr(agent, "ask_json", fake_json)
    with TestClient(app) as client:
        admin = auth(client, "admin@example.com", "AdminPassword123!")
        for email, role in [("business@example.com", "business"), ("legal@example.com", "legal"),
                            ("other@example.com", "business")]:
            response = client.post("/api/users", headers=admin,
                                   json={"email": email, "password": "Password123!", "role": role})
            assert response.status_code == 200, response.text
        legal_user = next(x for x in client.get("/api/users", headers=admin).json() if x["role"] == "legal")
        business = auth(client, "business@example.com", "Password123!")
        legal = auth(client, "legal@example.com", "Password123!")
        other = auth(client, "other@example.com", "Password123!")
        upload = client.post("/api/contracts", headers=business,
                             data={"title": "服务采购", "party": "采购方", "reviewer_id": legal_user["id"]},
                             files={"file": ("sample.docx", docx_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
        assert upload.status_code == 200, upload.text
        review_id = upload.json()["review_id"]
        assert run_once()
        owner_view = client.get(f"/api/reviews/{review_id}", headers=business).json()
        assert owner_view["status"] == "pending_legal"
        assert owner_view["findings"] == []
        assert client.get(f"/api/reviews/{review_id}", headers=other).status_code == 404
        report = client.get(f"/api/reviews/{review_id}", headers=legal).json()
        assert any(x["quote"] == "验收后30日内付款" for x in report["findings"])
        assert client.post(f"/api/reviews/{review_id}/publish", headers=legal).status_code == 409
        rejected_id = report["findings"][1]["id"]
        for index, finding in enumerate(report["findings"]):
            decision = "modified" if index == 0 else "rejected" if index == 1 else "confirmed"
            update = client.put(f"/api/reviews/{review_id}/findings/{finding['id']}", headers=legal,
                                json={"severity": finding["severity"], "status": decision,
                                      "reason": finding["reason"], "suggestion": finding["suggestion"],
                                      "reviewer_note": "驳回原因" if decision == "rejected" else "已核对"})
            assert update.status_code == 200, update.text
        assert client.post(f"/api/reviews/{review_id}/publish", headers=business).status_code == 403
        assert client.post(f"/api/reviews/{review_id}/publish", headers=legal).status_code == 200
        final = client.get(f"/api/reviews/{review_id}", headers=business).json()
        assert final["status"] == "published" and final["findings"]
        assert len(final["findings"]) == len(report["findings"]) - 1
        assert {f["status"] for f in final["findings"]} <= {"confirmed", "modified"}
        assert any(f["status"] == "modified" for f in final["findings"])
        assert [f["id"] for f in final["rejected_findings"]] == [rejected_id]
        assert final["rejected_findings"][0]["reviewer_note"] == "驳回原因"
        assert sum(final["risk_counts"].values()) == len(final["findings"])
        assert f"驳回 {len(final['rejected_findings'])} 项" in final["summary"]


def test_empty_and_scanned_pdf():
    from backend.parser import parse_document, ParseError
    import fitz
    import pytest
    with pytest.raises(ParseError, match="文件为空"):
        parse_document(b"", "empty.pdf")
    pdf = fitz.open(); pdf.new_page(); data = pdf.tobytes(); pdf.close()
    with pytest.raises(ParseError, match="扫描版"):
        parse_document(data, "scan.pdf")


def test_final_report_export_content_permissions_and_audit(monkeypatch):
    import hashlib
    from uuid import uuid4
    from sqlalchemy import select
    from backend.models import Finding, AuditEvent, now
    from backend.report_export import filename, disposition
    tenant='export-'+uuid4().hex[:8]
    password='ExportPassword123!'
    with SessionLocal.begin() as db:
        people={role:User(tenant_id=tenant,email=role+'@export.local',role=role if role in ('admin','legal') else 'business',password_hash=hasher.hash(password)) for role in ('admin','legal','owner','other')}
        db.add_all(people.values());db.flush()
        outsider=User(tenant_id=tenant+'-other',email='foreign@export.local',role='admin',password_hash=hasher.hash(password))
        db.add(outsider)
        contract=Contract(tenant_id=tenant,owner_id=people['owner'].id,reviewer_id=people['legal'].id,
            title='采购 / 合同\r\n测试',party='采购方',contract_type='purchase',filename='test.docx',file_path='unused',sha256='a'*64)
        db.add(contract);db.flush()
        review=Review(tenant_id=tenant,contract_id=contract.id,status='pending_legal',stage='待法务复核',facts={'amount':'100元'})
        db.add(review);db.flush();rid=review.id
        passage=Passage(tenant_id=tenant,contract_id=contract.id,ordinal=0,locator='第3段',text='验收后付款')
        db.add(passage);db.flush()
        db.add_all([Finding(tenant_id=tenant,review_id=rid,category='付款',severity='high',status='modified',passage_id=passage.id,
            quote='验收后付款',reason='法务最终意见\x00',suggestion='法务最终建议',reviewer_note='已核对',
            evidence=[{'document_id':'doc-source','chunk_id':'chunk-source','title':'采购指引','version':'2026.2','locator':'第8段','text':'来源条款全文'}]),
            Finding(tenant_id=tenant,review_id=rid,category='已驳回类别',severity='high',status='rejected',reason='原发现',suggestion='原建议',reviewer_note='驳回理由')])
    monkeypatch.setattr(agent,'ask_json',lambda *a:pytest.fail('导出不应调用模型'))
    with TestClient(app) as client:
        def login(email,t=tenant):
            r=client.post('/api/auth/login',json={'tenant_id':t,'email':email,'password':password})
            assert r.status_code==200
            return {'Authorization':'Bearer '+r.json()['token']}
        headers={role:login(role+'@export.local') for role in people}
        foreign=login('foreign@export.local',tenant+'-other')
        path=f'/api/reviews/{rid}/export.docx'
        assert client.get(path).status_code in (401,403)
        assert client.get(path,headers=headers['owner']).status_code==409
        assert client.get(path,headers=headers['other']).status_code==404
        assert client.get(path,headers=foreign).status_code==404
        assert client.post(f'/api/reviews/{rid}/publish',headers=headers['legal']).status_code==200
        for role in ('owner','legal','admin'):
            response=client.get(path,headers=headers[role])
            assert response.status_code==200,response.text
            assert response.headers['content-type'].startswith('application/vnd.openxmlformats')
            assert response.headers['cache-control']=='no-store'
            assert response.headers['content-disposition'].isascii()
            doc=Document(io.BytesIO(response.content))
            assert doc.styles['Title']._element.find('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pBdr') is None
            paragraphs=[p.text for p in doc.paragraphs]
            text='\n'.join(paragraphs)
            split=paragraphs.index('附录 已驳回的发现')
            assert '已驳回类别' not in '\n'.join(paragraphs[:split])
            for value in ('法务最终意见','法务最终建议','采购指引','2026.2','第8段','来源条款全文','驳回理由','第3段','报告编号：'+rid,'legal@export.local'):
                assert value in text
            assert doc.tables[0].cell(1,0).text=='1'
            with SessionLocal() as db:
                event=db.scalar(select(AuditEvent).where(AuditEvent.action=='report.exported',AuditEvent.target_id==rid).order_by(AuditEvent.created_at.desc()))
                assert event.details['sha256']==hashlib.sha256(response.content).hexdigest()
                assert event.details['confirmed_findings']==1 and event.details['rejected_findings']==1
        assert '\r' not in filename('采购 / 合同\r\n测试') and '/' not in filename('采购 / 合同\r\n测试')
        assert '\n' not in disposition('采购 / 合同\r\n测试')


def test_execution_telemetry_records_success_failure_and_missing_usage(monkeypatch):
    import json
    import httpx
    from uuid import uuid4
    import backend.llm as llm
    from backend.models import WorkJob, JobAttempt, now
    from backend.execution import Execution
    from backend.telemetry import measure, attempt_summary, token_counts
    with SessionLocal.begin() as db:
        job=WorkJob(kind='review',target_id=str(uuid4()),tenant_id='telemetry-test',status='completed')
        db.add(job);db.flush()
        execution_id=str(uuid4())
        db.add(JobAttempt(id=execution_id,job_id=job.id,worker_id='unit',status='completed',
                         completed_at=now(),telemetry={'schema_version':1,'queue_wait_ms':123,'stages':[],'model_calls':[]}))
        execution=Execution(job.id,execution_id,'review',job.target_id,job.tenant_id)
    replies=[httpx.Response(200,json={'choices':[{'message':{'content':'{"ok": true}'}}],
                    'usage':{'prompt_tokens':10,'completion_tokens':5,'total_tokens':15}}),httpx.Response(503)]
    original=httpx.Client
    monkeypatch.setattr(llm.httpx,'Client',lambda **kwargs:original(transport=httpx.MockTransport(lambda request:replies.pop(0)),**kwargs))
    with measure(execution,'facts'):
        assert llm.ask_json('JSON','secret-contract-text')=={'ok':True}
    with pytest.raises(httpx.HTTPStatusError), measure(execution,'assess'):
        llm.ask_json('JSON','secret-contract-text')
    with SessionLocal() as db:
        stats=attempt_summary(db,execution_id)
        assert stats['model_call_count']==2 and stats['model_failures']==1
        assert stats['known_total_tokens']==15 and stats['calls_missing_usage']==1
        assert [s['status'] for s in stats['stages']]==['completed','failed']
        assert 'secret-contract-text' not in json.dumps(stats)
    assert token_counts({'total_tokens':True})['total_tokens'] is None


def test_legal_review_timer_idempotence_permissions_and_publish(monkeypatch):
    from datetime import timedelta
    from sqlalchemy import select
    from backend.models import LegalReviewSession, now
    monkeypatch.setattr(agent,'ask_json',fake_json)
    with TestClient(app) as client:
        admin=auth(client,'admin@example.com','AdminPassword123!')
        users={}
        for role in ('legal','business'):
            users[role]=client.post('/api/users',headers=admin,json={'email':role+'-timing@test.local','password':'Password123!','role':role}).json()['id']
        legal=auth(client,'legal-timing@test.local','Password123!')
        business=auth(client,'business-timing@test.local','Password123!')
        upload=client.post('/api/contracts',headers=business,data={'title':'复核计时测试','party':'采购方','reviewer_id':users['legal']},files={'file':('sample.docx',docx_bytes())})
        assert upload.status_code==200,upload.text
        rid=upload.json()['review_id'];assert run_once()
        base=f'/api/reviews/{rid}/legal-timing'
        assert client.get(base,headers=legal).json()['total_seconds'] is None
        assert client.post(base+'/start',headers=admin).status_code==403
        assert client.post(base+'/start',headers=business).status_code==403
        assert client.get(base,headers=business).status_code==403
        assert client.post(base+'/pause',headers=legal).status_code==409
        for _ in range(2): assert client.post(base+'/start',headers=legal).json()['sessions']==1
        with SessionLocal.begin() as db:
            row=db.scalar(select(LegalReviewSession).where(LegalReviewSession.review_id==rid))
            row.started_at=now()-timedelta(seconds=10)
        paused=client.post(base+'/pause',headers=legal).json()
        assert paused['status']=='paused' and paused['total_seconds']>=10
        assert client.post(base+'/pause',headers=legal).json()==paused
        assert client.post(base+'/complete',headers=legal).json()['status']=='completed'
        assert client.post(base+'/start',headers=legal).json()['sessions']==2
        report=client.get(f'/api/reviews/{rid}',headers=legal).json()
        for finding in report['findings']:
            assert client.put(f"/api/reviews/{rid}/findings/{finding['id']}",headers=legal,json={
                'severity':finding['severity'],'status':'confirmed','reason':finding['reason'],'suggestion':finding['suggestion']}).status_code==200
        assert client.post(f'/api/reviews/{rid}/publish',headers=legal).status_code==200
        completed=client.get(base,headers=legal).json()
        assert completed['status']=='completed' and completed['total_seconds']>=paused['total_seconds']
        assert client.get(base,headers=business).json()==completed
        assert client.post(base+'/start',headers=legal).status_code==409


def test_rule_scope_snapshots_and_unknown_rule_references(monkeypatch):
    from sqlalchemy import select
    from backend.models import Rule
    from backend.rules import applicable_rules
    observed=[]
    def model(system,message):
        import json
        if '信息提取' in system: return fake_json(system,message)
        data=json.loads(message)
        observed.append(data)
        p=next(p for p in data['passages'] if '付款：' in p['text'])
        return {'findings':[{'category':'付款','severity':'medium','passage_id':p['id'],
          'quote':'验收后30日内付款','reason':'检查付款条件','suggestion':'请核对付款安排',
          'rule_ids':[r['id'] for r in data['rules']],'evidence_chunk_ids':[]}]}
    monkeypatch.setattr(agent,'ask_json',model)
    with TestClient(app) as client:
        with SessionLocal.begin() as db:
            admin_user=User(tenant_id='scoped-rules',email='admin@rules.test',role='admin',password_hash=hasher.hash('Password123!'))
            db.add(admin_user)
        login=client.post('/api/auth/login',json={'tenant_id':'scoped-rules','email':'admin@rules.test','password':'Password123!'})
        admin={'Authorization':'Bearer '+login.json()['token']}
        legal_id=client.post('/api/users',headers=admin,json={'email':'legal@rules.test','password':'Password123!','role':'legal'}).json()['id']
        ids={}
        for name,typ,party in [('general','general','any'),('buyer','purchase','buyer'),('seller','purchase','seller'),('sales','sales','any')]:
            result=client.post('/api/rules',headers=admin,json={'category':'付款','instruction':name,'contract_type':typ,'party':party})
            assert result.status_code==200,result.text
            ids[name]=result.json()['id']
        assert client.post('/api/rules',headers=admin,json={'category':'付款','instruction':'invalid','contract_type':'fake'}).status_code==422
        reports=[]
        for party,names in [('采购方',{'general','buyer'}),('销售方',{'general','seller'})]:
            upload=client.post('/api/contracts',headers=admin,data={'title':'范围测试','party':party,'contract_type':'purchase','reviewer_id':legal_id},files={'file':('test.docx',docx_bytes())})
            assert upload.status_code==200,upload.text
            assert run_once()
            report=client.get('/api/reviews/'+upload.json()['review_id'],headers=admin).json()
            assert report['contract_type']=='purchase'
            assert {r['id'] for r in report['rule_snapshot']}=={ids[name] for name in names}
            refs=next(f['rule_refs'] for f in report['findings'] if f['category']=='付款')
            assert {r['id'] for r in refs}=={ids[name] for name in names}
            reports.append(report)
        before=reports[0]
        assert client.put('/api/rules/'+ids['buyer'],headers=admin,json={'category':'付款','instruction':'new policy','contract_type':'sales','party':'seller'}).status_code==200
        assert client.get('/api/reviews/'+before['id'],headers=admin).json()==before
        with SessionLocal() as db:
            assert not applicable_rules(db,'foreign-tenant')
        monkeypatch.setattr(agent,'stage',lambda *args:None)
        invalid=agent.validate({'passages':[{'id':'p','text':'付款条款','locator':'第1段'}],
            'rules':before['rule_snapshot'],'knowledge_by_passage':{},'findings':[{'category':'付款','severity':'high',
            'passage_id':'p','quote':'付款条款','reason':'核对','suggestion':'核对','rule_ids':[ids['sales']]}]})
        assert invalid['findings'][0]['rule_refs']==[] and invalid['findings'][0]['needs_verification']


def test_structured_output_retries_and_fails_without_fabrication(monkeypatch):
    calls=[]
    def invalid(*args):
        calls.append(1)
        return {'findings':[{'category':'付款','severity':'critical','reason':'bad','suggestion':'bad'}]}
    monkeypatch.setattr(agent,'ask_json',invalid)
    with pytest.raises(ValueError,match='两次尝试均失败'):
        agent.structured('JSON','sample',agent.RiskBatch)
    assert len(calls)==2
    with pytest.raises(Exception):
        agent.ContractFacts.model_validate({'amount':{'unknown':'not text'}})


def test_contract_facts_accepts_party_names_as_model_list(monkeypatch):
    monkeypatch.setattr(agent, "ask_json", lambda *_: {
        "parties": ["甲方：示例采购公司", "  ", "乙方：示例供应商"], "amount": "100元",
    })
    facts = agent.structured(agent.FACT_PROMPT, "虚构合同", agent.ContractFacts)
    assert facts["parties"] == "甲方：示例采购公司；乙方：示例供应商"
    assert facts["amount"] == "100元"


@pytest.mark.parametrize("return_error", [False, True])
def test_stale_result_and_failure_cannot_overwrite_published_report(monkeypatch, return_error):
    from datetime import timedelta
    from types import SimpleNamespace
    from sqlalchemy import select
    import pytest
    from backend.models import WorkJob, Finding, JobAttempt, now
    from backend.worker import claim
    from backend.execution import LeaseLost, abandon

    monkeypatch.setattr(agent, "ask_json", fake_json)
    original_graph = agent.graph
    with TestClient(app) as client:
        admin = auth(client, "admin@example.com", "AdminPassword123!")
        email=f"fence-legal-{return_error}@test.local"
        created=client.post('/api/users',headers=admin,json={"email":email,"password":"Password123!","role":"legal"})
        reviewer_id=created.json()['id']
        legal=auth(client,email,"Password123!")
        response=client.post('/api/contracts',headers=admin,data={"title":"执行权测试","party":"采购方","reviewer_id":reviewer_id},files={"file":("sample.docx",docx_bytes())})
        rid=response.json()['review_id']
        first=claim('same-worker')
        assert first and first.target_id==rid
        def stale_graph(state):
            result=original_graph().invoke(state)
            with SessionLocal.begin() as db:
                db.get(WorkJob,first.job_id).lease_until=now()-timedelta(seconds=1)
            second=claim('same-worker')
            assert second.execution_id!=first.execution_id
            with monkeypatch.context() as patch:
                patch.setattr(agent,'graph',original_graph)
                agent.run_review(second)
            report=client.get(f'/api/reviews/{rid}',headers=legal).json()
            for item in report['findings']:
                assert client.put(f"/api/reviews/{rid}/findings/{item['id']}",headers=legal,json={
                    'severity':item['severity'],'status':'confirmed','reason':item['reason'],
                    'suggestion':item['suggestion'],'reviewer_note':'有效结果'}).status_code==200
            assert client.post(f'/api/reviews/{rid}/publish',headers=legal).status_code==200
            if return_error:
                raise RuntimeError("旧进程迟到的错误")
            return result
        monkeypatch.setattr(agent,'graph',lambda:SimpleNamespace(invoke=stale_graph))
        with pytest.raises(LeaseLost): agent.run_review(first)
        abandon(first)
        before=client.get(f'/api/reviews/{rid}',headers=legal).json()
        assert before['status']=='published'
        with pytest.raises(LeaseLost): agent.stage({'execution':first},'旧进程更新')
        with pytest.raises(LeaseLost): agent.run_review(first)
        after=client.get(f'/api/reviews/{rid}',headers=legal).json()
        assert before==after
        history=client.get(f'/api/operations/jobs/{first.job_id}/attempts',headers=admin).json()
        assert sorted(item['status'] for item in history['items'])==['completed','lost']
        assert client.get(f'/api/operations/jobs/{first.job_id}/attempts',headers=legal).status_code==403


def test_account_security_audit_and_revocation():
    from sqlalchemy import select
    from backend.models import AuditEvent
    with TestClient(app) as client:
        with SessionLocal.begin() as db:
            people=[User(tenant_id=tenant,email=f"{role}@security.test",role=role,
                         password_hash=hasher.hash("Password123!"))
                    for tenant,role in [("security-a","admin"),("security-a","business"),
                                        ("security-b","admin")]]
            db.add_all(people);db.flush()
            admin_id, target_id, foreign_id=[u.id for u in people]
        def login(tenant,role,password="Password123!"):
            return client.post('/api/auth/login',json={"tenant_id":tenant,
                 "email":f"{role}@security.test","password":password})
        def header(response):
            assert response.status_code==200,response.text
            return {"Authorization":"Bearer "+response.json()["token"]}
        admin=header(login("security-a","admin"))
        business=header(login("security-a","business"))
        foreign=header(login("security-b","admin"))
        assert client.get('/api/security/audit',headers=business).status_code==403
        assert client.patch(f'/api/security/users/{target_id}/active',headers=foreign,json={"active":False}).status_code==404
        assert client.patch(f'/api/security/users/{admin_id}/active',headers=admin,json={"active":False}).status_code==409
        assert client.patch(f'/api/security/users/{target_id}/active',headers=business,json={"active":False}).status_code==403
        assert client.patch(f'/api/security/users/{target_id}/active',headers=admin,json={"active":False}).status_code==200
        assert client.get('/api/reviews',headers=business).status_code==401
        assert login("security-a","business").status_code==401
        assert client.patch(f'/api/security/users/{target_id}/active',headers=admin,json={"active":True}).status_code==200
        assert client.get('/api/reviews',headers=business).status_code==401
        business=header(login("security-a","business"))
        assert client.post('/api/auth/password',headers=business,json={"current_password":"wrong","new_password":"NewPassword123!"}).status_code==400
        changed=client.post('/api/auth/password',headers=business,json={"current_password":"Password123!","new_password":"NewPassword123!"})
        assert changed.status_code==200,changed.text
        assert client.get('/api/reviews',headers=business).status_code==401
        assert login("security-a","business").status_code==401
        assert login("security-a","business","NewPassword123!").status_code==200
        for _ in range(5):
            assert login("security-a","business","bad-secret").status_code==401
        blocked=login("security-a","business","NewPassword123!")
        assert blocked.status_code==429 and int(blocked.headers['retry-after'])>0
        # A new API instance must respect the persisted limit as well.
    with TestClient(app) as client:
        assert login("security-a","business","NewPassword123!").status_code==429
        result=client.get('/api/security/audit',headers=admin)
        assert result.status_code==200
        assert 'bad-secret' not in result.text and 'NewPassword123!' not in result.text and 'Password123!' not in result.text
        actions=client.get('/api/security/audit?limit=100',headers=admin).json()['items']
        assert {'user.disabled','user.enabled','password.changed','login.failed','login.blocked','access.denied'}<=set(x['action'] for x in actions)
        foreign_events=client.get('/api/security/audit',headers=foreign).json()['items']
        assert not any(x['action']=='password.changed' for x in foreign_events)
        assert client.get('/api/security/audit?limit=101',headers=admin).status_code==422


def test_task_monitor_permissions_filters_and_expiry():
    from datetime import timedelta
    from sqlalchemy import select, delete
    from backend.models import WorkJob, now

    with TestClient(app) as client:
        with SessionLocal.begin() as db:
            for tenant, role in [("monitor-a", "admin"), ("monitor-a", "legal"),
                                 ("monitor-a", "business"), ("monitor-b", "admin")]:
                db.add(User(tenant_id=tenant, role=role, email=f"{role}@{tenant}.test",
                            password_hash=hasher.hash("Password123!")))
            for status, kind, age in [("queued", "review", 180), ("processing", "evaluation", 150),
                                      ("failed", "review", 30), ("completed", "review", 1)]:
                db.add(WorkJob(tenant_id="monitor-a", kind=kind, target_id=f"monitor-{status}",
                    status=status, updated_at=now()-timedelta(seconds=age),
                    lease_until=now()-timedelta(seconds=10) if status=="processing" else None,
                    attempts=1, error="secret error must not be exposed" if status=="failed" else None))
            db.add(WorkJob(tenant_id="monitor-b",kind="review",target_id="foreign-secret",status="queued"))
        def login(tenant,role):
            result=client.post("/api/auth/login",json={"tenant_id":tenant,"email":f"{role}@{tenant}.test","password":"Password123!"})
            assert result.status_code==200
            return {"Authorization":"Bearer "+result.json()["token"]}
        for role in ("legal", "business"):
            assert client.get("/api/operations/jobs",headers=login("monitor-a",role)).status_code==403
        admin=login("monitor-a","admin")
        response=client.get("/api/operations/jobs",headers=admin)
        assert response.status_code==200
        data=response.json()
        assert data["summary"]=={"queued":1,"processing":1,"failed":1,"completed":1,"expired":1,"long_waiting":1}
        assert data["total"]==4
        assert "foreign-secret" not in response.text and "secret error" not in response.text
        assert next(item for item in data["items"] if item["status"]=="processing")["lease_expired"] is True
        filtered=client.get("/api/operations/jobs?status=queued&kind=review&limit=1",headers=admin).json()
        assert filtered["total"]==1 and len(filtered["items"])==1
        assert filtered["items"][0]["waiting_seconds"]>=180
        assert client.get("/api/operations/jobs?status=invalid",headers=admin).status_code==422
        assert client.get("/api/operations/jobs?offset=-1",headers=admin).status_code==422
        foreign=client.get("/api/operations/jobs",headers=login("monitor-b","admin")).json()
        assert foreign["total"]==1 and foreign["items"][0]["target_id"]=="foreign-secret"
        with SessionLocal.begin() as db:
            db.execute(delete(WorkJob).where(WorkJob.tenant_id.in_(["monitor-a","monitor-b"])))


def test_legacy_database_migrates_without_losing_rows(monkeypatch):
    from sqlalchemy import create_engine, inspect, select, func
    from sqlalchemy.orm import Session
    from alembic import command
    from alembic.config import Config
    from backend.config import settings
    import backend.schema as schema

    url = f"sqlite:///{(ROOT / 'legacy-migration.db').as_posix()}"
    legacy_engine = create_engine(url)
    with monkeypatch.context() as patch:
        patch.setenv("DATABASE_URL", url)
        settings.cache_clear()
        command.upgrade(Config("alembic.ini"), "0001")
    with legacy_engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE alembic_version")
    with legacy_engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO users (id,tenant_id,email,password_hash,role,active) "
                                   "VALUES ('legacy','migration-test','preserved@local.test','unused','admin',1)")
    with monkeypatch.context() as patch:
        patch.setattr(schema, "engine", legacy_engine)
        patch.setenv("DATABASE_URL", url)
        settings.cache_clear()
        result = schema.migrate_database()
    settings.cache_clear()
    assert result["adopted_revision"] == "0001"
    assert result["current_revision"] == "0007"
    assert inspect(legacy_engine).has_table("work_jobs")
    with Session(legacy_engine) as db:
        assert db.scalar(select(func.count()).select_from(User).where(
            User.email == "preserved@local.test")) == 1
    legacy_engine.dispose()


def test_worker_recovers_expired_job_after_api_restart(monkeypatch):
    from datetime import timedelta
    from sqlalchemy import select
    from backend.models import WorkJob, ReviewRun, now

    monkeypatch.setattr(agent, "ask_json", fake_json)
    with TestClient(app) as client:
        admin = auth(client, "admin@example.com", "AdminPassword123!")
        client.post("/api/users", headers=admin,
                    json={"email": "durable-owner@test.local", "password": "Password123!", "role": "business"})
        client.post("/api/users", headers=admin,
                    json={"email": "durable-legal@test.local", "password": "Password123!", "role": "legal"})
        legal_id = next(u["id"] for u in client.get("/api/users", headers=admin).json()
                        if u["email"] == "durable-legal@test.local")
        owner = auth(client, "durable-owner@test.local", "Password123!")
        response = client.post("/api/contracts", headers=owner,
            data={"title": "持久任务验证", "party": "采购方", "reviewer_id": legal_id},
            files={"file": ("sample.docx", docx_bytes())})
        assert response.status_code == 200
        review_id = response.json()["review_id"]
        assert client.get(f"/api/reviews/{review_id}", headers=owner).json()["status"] == "queued"
        with SessionLocal.begin() as db:
            job = db.scalar(select(WorkJob).where(WorkJob.target_id == review_id))
            job.status, job.worker_id = "processing", "dead-worker"
            job.attempts, job.lease_until = 1, now() + timedelta(minutes=5)
            db.get(Review, review_id).status = "processing"
            db.add(ReviewRun(tenant_id=job.tenant_id, review_id=review_id,
                             status="processing", provenance={}))
    with TestClient(app) as client:
        assert client.get(f"/api/reviews/{review_id}", headers=owner).json()["status"] == "processing"
        assert run_once() is False
        with SessionLocal.begin() as db:
            job = db.scalar(select(WorkJob).where(WorkJob.target_id == review_id))
            job.lease_until = now() - timedelta(seconds=1)
        assert run_once() is True
        assert client.get(f"/api/reviews/{review_id}", headers=owner).json()["status"] == "pending_legal"
        with SessionLocal() as db:
            job = db.scalar(select(WorkJob).where(WorkJob.target_id == review_id))
            assert job.status == "completed" and job.attempts == 2
            history = db.scalars(select(ReviewRun).where(ReviewRun.review_id == review_id)).all()
            assert sorted(run.status for run in history) == ["completed", "failed"]


def test_model_failure_can_retry_and_tenant_isolation(monkeypatch):
    def fail_model(*args): raise RuntimeError("model unavailable")
    monkeypatch.setattr(agent, "ask_json", fail_model)
    with TestClient(app) as client:
        with SessionLocal.begin() as db:
            own = User(tenant_id="tenant-a", email="owner@a.test", password_hash=hasher.hash("Password123!"), role="business")
            legal = User(tenant_id="tenant-a", email="legal@a.test", password_hash=hasher.hash("Password123!"), role="legal")
            foreign = User(tenant_id="tenant-b", email="owner@b.test", password_hash=hasher.hash("Password123!"), role="business")
            db.add_all([own, legal, foreign]); db.flush()
            legal_id = legal.id
        def login_tenant(tenant, email):
            response = client.post("/api/auth/login", json={"tenant_id": tenant, "email": email, "password": "Password123!"})
            assert response.status_code == 200
            return {"Authorization": "Bearer " + response.json()["token"]}
        owner = login_tenant("tenant-a", "owner@a.test")
        outsider = login_tenant("tenant-b", "owner@b.test")
        upload = client.post("/api/contracts", headers=owner,
                             data={"title": "失败样例", "party": "采购方", "reviewer_id": legal_id},
                             files={"file": ("sample.docx", docx_bytes())})
        assert upload.status_code == 200, upload.text
        rid = upload.json()["review_id"]
        assert run_once()
        failed = client.get(f"/api/reviews/{rid}", headers=owner).json()
        assert failed["status"] == "failed" and "model unavailable" in failed["error"]
        assert client.get(f"/api/reviews/{rid}", headers=outsider).status_code == 404
        monkeypatch.setattr(agent, "ask_json", fake_json)
        assert client.post(f"/api/reviews/{rid}/retry", headers=owner).status_code == 200
        assert run_once()
        assert client.get(f"/api/reviews/{rid}", headers=owner).json()["status"] == "pending_legal"


def test_unverifiable_model_citations_are_removed(monkeypatch):
    monkeypatch.setattr(agent, "stage", lambda *args: None)
    result = agent.validate({"review_id": "x", "passages": [{"id": "p1", "locator": "第1段", "text": "付款期为三十日"}],
                             "knowledge_by_passage": {"p1": []}, "findings": [{"category": "付款", "severity": "high",
                             "passage_id": "p1", "quote": "付款期为三日", "reason": "待核对",
                             "suggestion": "修订", "evidence_chunk_ids": ["invented"]}]})
    finding = result["findings"][0]
    assert finding["passage_id"] is None
    assert finding["quote"] is None
    assert finding["evidence"] == []
    assert finding["needs_verification"] is True


def test_sales_sample_has_dispute_clause_and_keeps_existing_risk(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "samples" / "产品销售合同_测试样本.docx"
    passages = [{"id": str(index), **passage} for index, passage in
                enumerate(agent.parse_document(path.read_bytes(), path.name))]
    clause = next(passage for passage in passages if "具体处理方式由乙方单方决定" in passage["text"])
    detected_risk = {"category": "争议处理", "severity": "high", "passage_id": clause["id"],
                     "quote": "具体处理方式由乙方单方决定", "reason": "处理方式由对方单方决定"}
    monkeypatch.setattr(agent, "stage", lambda *args: None)

    for drafts in ([], [detected_risk]):
        findings = agent.validate({"passages": passages, "knowledge_by_passage": {},
                                   "findings": drafts})["findings"]
        dispute_findings = [finding for finding in findings
                            if finding["category"] in {"争议处理", "争议解决"}]
        assert [finding["quote"] for finding in dispute_findings] == [f["quote"] for f in drafts]


@pytest.mark.parametrize(("paragraphs", "expect_reminder"), [
    (["第一条 履行期限", "服务期限为一年。"], True),
    (["第七条 争议处理", "具体约定待补充。"], True),
    (["第七条 争议处理……15", "目录条目，正文无相应约定。"], True),
    (["第七条 争议处理", "第八条 其他", "变更范围由双方协商解决。"], True),
    (["第七条 争议处理\n第八条 其他\n变更范围由双方协商解决。"], True),
    (["第七条 纠纷处理：协商不成的，提交仲裁委员会仲裁。"], False),
    (["争议处理\n协商未果的，向有管辖权的人民法院提起诉讼。"], False),
])
def test_dispute_reminder_checks_procedure_under_alternate_heading(monkeypatch, paragraphs, expect_reminder):
    monkeypatch.setattr(agent, "stage", lambda *args: None)
    passages = [{"id": str(index), "text": text} for index, text in enumerate(paragraphs)]
    findings = agent.validate({"passages": passages, "knowledge_by_passage": {}, "findings": []})["findings"]
    reminders = [finding for finding in findings if finding["category"] == "争议解决"]
    assert bool(reminders) is expect_reminder
    if reminders:
        assert reminders[0]["needs_verification"] is True
        assert reminders[0]["quote"] is None


def test_clause_scoped_knowledge_and_citations(monkeypatch):
    from backend.retrieval import clause_sections
    from types import SimpleNamespace

    parts = [{"id": "payment", "locator": "第1段", "text": "第一条 付款：验收后三十日支付。"},
             {"id": "delivery", "locator": "第2段", "text": "第二条 交付：签约后十日交付。"}]
    sections = clause_sections(parts)
    assert len(sections) == 2
    queries = []

    def fake_retrieve_many(db, tenant_id, values):
        queries.extend(values)
        return [[{"chunk_id": f"k{i}", "document_id": f"d{i}", "title": "制度",
                 "version": "v1", "locator": "第1段", "text": value}]
                for i, value in enumerate(values)]

    monkeypatch.setattr(agent, "retrieve_many", fake_retrieve_many)
    monkeypatch.setattr(agent, "stage", lambda *args: None)
    class FakeDb:
        def __enter__(self): return self
        def __exit__(self, *args): return None
        def get(self, *args): return SimpleNamespace(tenant_id="default")
        def scalars(self, *args): return SimpleNamespace(all=lambda: [])

    monkeypatch.setattr(agent, "SessionLocal", FakeDb)
    knowledge = agent.context({"review_id": "x", "tenant_id": "default",
                               "passages": parts})["knowledge_by_passage"]
    assert "付款" in queries[0] and "交付" not in queries[0]
    assert "交付" in queries[1] and "付款" not in queries[1]
    result = agent.validate({"review_id": "x", "passages": parts,
                             "knowledge_by_passage": knowledge,
                             "findings": [{"category": "付款", "severity": "high",
                                           "passage_id": "payment", "quote": "验收后三十日支付",
                                           "reason": "付款风险", "suggestion": "修改付款期限",
                                           "evidence_chunk_ids": ["k0", "k1"]}]})
    assert [e["chunk_id"] for e in result["findings"][0]["evidence"]] == ["k0"]


def test_chat_finds_late_contract_clause(monkeypatch):
    import backend.main as main

    monkeypatch.setattr(main, "retrieve", lambda *args: [])

    def answer(system, message):
        import json
        sources = json.loads(message)["sources"]
        late = next(s for s in sources if "违约金为合同价款百分之十" in s["text"])
        return {"answer": "违约金为合同价款百分之十。", "cited_ids": [late["source_id"]]}

    monkeypatch.setattr(main, "ask_json", answer)
    with TestClient(app) as client:
        with SessionLocal.begin() as db:
            user = User(tenant_id="chat-tenant", email="chat@example.com",
                        password_hash=hasher.hash("Password123!"), role="business")
            db.add(user); db.flush()
            contract = Contract(tenant_id=user.tenant_id, owner_id=user.id, reviewer_id=user.id,
                                title="长合同", party="采购方", filename="sample.docx",
                                file_path="unused", sha256="0" * 64)
            db.add(contract); db.flush()
            contract_id = contract.id
            db.add_all([Passage(tenant_id=user.tenant_id, contract_id=contract_id,
                                ordinal=i, locator=f"第{i + 1}段",
                                text=("第十二条 违约责任：违约金为合同价款百分之十。" if i == 14
                                      else f"第{i + 1}条 交付安排：第{i + 1}批货物按时交付。"))
                        for i in range(15)])
        login = client.post("/api/auth/login", json={"tenant_id": "chat-tenant", "email": "chat@example.com",
                                                  "password": "Password123!"})
        assert login.status_code == 200
        headers = {"Authorization": "Bearer " + login.json()["token"]}
        result = client.post("/api/chat", headers=headers,
                             json={"contract_id": contract_id, "question": "违约金如何约定？"})
        assert result.status_code == 200, result.text
        assert len(result.json()["sources"]) == 1
        assert result.json()["sources"][0]["locator"] == "第15段"


def test_batched_knowledge_retrieval_filters_inactive_and_other_tenants(monkeypatch):
    import json
    import backend.knowledge as knowledge

    class Vector:
        def tolist(self): return [0.1] * 512

    class Encoder:
        def encode(self, queries, normalize_embeddings=True):
            assert queries == ["付款", "交付"]
            return [Vector() for _ in queries]

    class Milvus:
        def search(self, **kwargs):
            assert len(kwargs["data"]) == 2
            tenant_filter, document_filter = kwargs["filter"].split(" and ")
            assert json.loads(tenant_filter.removeprefix("tenant_id == ")) == "retrieval-a"
            assert json.loads(document_filter.removeprefix("document_id in ")) == [active_doc_id]
            assert kwargs["consistency_level"] == "Strong"
            return [[{"id": active_id}, {"id": inactive_id}, {"id": foreign_id}],
                    [{"id": foreign_id}, {"id": active_id}]]

    monkeypatch.setattr(knowledge, "embedder", lambda: Encoder())
    monkeypatch.setattr(knowledge, "milvus", lambda: Milvus())
    with TestClient(app):
        with SessionLocal.begin() as db:
            docs = [KnowledgeDocument(tenant_id=tenant, title=title, kind="policy",
                                      version="v1", active=is_active)
                    for tenant, title, is_active in [("retrieval-a", "有效", True),
                                                      ("retrieval-a", "失效", False),
                                                      ("retrieval-b", "他租户", True)]]
            db.add_all(docs); db.flush()
            active_doc_id = docs[0].id
            chunks = [KnowledgeChunk(tenant_id=doc.tenant_id, document_id=doc.id,
                                     ordinal=0, locator="第1段", text=doc.title)
                      for doc in docs]
            db.add_all(chunks); db.flush()
            active_id, inactive_id, foreign_id = [c.id for c in chunks]
        with SessionLocal() as db:
            results = knowledge.retrieve_many(db, "retrieval-a", ["付款", "交付"])
    assert [[item["chunk_id"] for item in group] for group in results] == [[active_id], [active_id]]
    assert all(item["version"] == "v1" for group in results for item in group)


def test_knowledge_upload_reports_index_failure_and_can_retry(monkeypatch):
    import backend.main as main
    from sqlalchemy import select

    def fail_index(chunks):
        raise RuntimeError("index unavailable")

    monkeypatch.setattr(main, "index_chunks", fail_index)
    with TestClient(app) as client:
        admin = auth(client, "admin@example.com", "AdminPassword123!")
        payload = {"title": "上传失败重试测试", "kind": "policy", "version": "v1"}
        files = {"file": ("guide.docx", docx_bytes())}
        failed = client.post("/api/knowledge", headers=admin, data=payload, files=files)
        assert failed.status_code == 503
        assert "index unavailable" in failed.json()["detail"]
        with SessionLocal() as db:
            assert db.scalar(select(KnowledgeDocument.id).where(
                KnowledgeDocument.title == payload["title"])) is None
        monkeypatch.setattr(main, "index_chunks", lambda chunks: None)
        uploaded = client.post("/api/knowledge", headers=admin, data=payload, files=files)
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["chunks"] > 0


def test_missing_local_embedding_model_has_actionable_error(monkeypatch):
    import backend.knowledge as knowledge
    from types import SimpleNamespace
    import pytest

    monkeypatch.setattr(knowledge, "settings", lambda: SimpleNamespace(embedding_model="models/missing"))
    knowledge.embedder.cache_clear()
    with pytest.raises(FileNotFoundError, match="download_embedding_model"):
        knowledge.embedder()


def test_knowledge_question_prefers_relevant_rule_over_document_title(monkeypatch):
    import backend.knowledge as knowledge
    from types import SimpleNamespace

    class FakeDb:
        def scalars(self, query):
            return SimpleNamespace(all=lambda: ["采购合同审阅指引"])

    candidates = [{"chunk_id": "title", "title": "采购合同审阅指引", "text": "采购合同审阅指引 试用版"}]
    candidates += [{"chunk_id": f"other-{i}", "title": "销售合同审阅指引",
                    "text": f"核对交付与服务安排 第{i}项"} for i in range(5)]
    candidates += [{"chunk_id": "payment", "title": "采购合同审阅指引",
                    "text": "付款条件：核对每期付款金额、触发条件、付款期限和收款账户。"}]

    def fake_many(db, tenant_id, queries, limit):
        assert "采购合同审阅指引" not in queries[0]
        return [candidates]

    monkeypatch.setattr(knowledge, "retrieve_many", fake_many)
    result = knowledge.retrieve(FakeDb(), "default", "采购合同审阅指引对付款条件要求核对什么？")
    assert result[0]["chunk_id"] == "payment"
    assert "title" not in [item["chunk_id"] for item in result]


def test_chat_discards_unknown_source_label(monkeypatch):
    import backend.main as main

    monkeypatch.setattr(main, "retrieve", lambda *args: [{"chunk_id": "real-id",
        "document_id": "doc", "title": "审阅指引", "version": "v1",
        "locator": "第1段", "text": "付款条件应写明期限。"}])
    monkeypatch.setattr(main, "ask_json", lambda *args: {
        "answer": "付款期限明确。", "cited_ids": ["S999"]})
    with TestClient(app) as client:
        admin = auth(client, "admin@example.com", "AdminPassword123!")
        response = client.post("/api/chat", headers=admin, json={"question": "付款期限？"})
        assert response.status_code == 200
        assert response.json()["sources"] == []
        assert "未给出可核查的来源编号" in response.json()["answer"]


def test_feedback_and_repeatable_evaluation_without_changing_published_report(monkeypatch):
    from sqlalchemy import select
    from backend.models import FindingFeedback, ReviewRun

    monkeypatch.setattr(agent, "ask_json", fake_json)
    monkeypatch.setattr(agent, "retrieve_many", lambda db, tenant, queries: [[] for _ in queries])
    with TestClient(app) as client:
        with SessionLocal.begin() as db:
            people = [("quality-admin", "admin"), ("quality-owner", "business"),
                      ("quality-legal", "legal"), ("quality-other", "legal")]
            created = [User(tenant_id="quality-a", email=f"{name}@test.local",
                            password_hash=hasher.hash("Password123!"), role=role)
                       for name, role in people]
            foreign = User(tenant_id="quality-b", email="foreign-admin@test.local",
                           password_hash=hasher.hash("Password123!"), role="admin")
            db.add_all([*created, foreign]); db.flush()
            reviewer_id = created[2].id

        def login(tenant, email):
            response = client.post("/api/auth/login", json={"tenant_id": tenant,
                "email": email, "password": "Password123!"})
            assert response.status_code == 200, response.text
            return {"Authorization": "Bearer " + response.json()["token"]}

        admin = login("quality-a", "quality-admin@test.local")
        owner = login("quality-a", "quality-owner@test.local")
        legal = login("quality-a", "quality-legal@test.local")
        other = login("quality-a", "quality-other@test.local")
        foreign_admin = login("quality-b", "foreign-admin@test.local")
        upload = client.post("/api/contracts", headers=owner,
            data={"title": "固定采购样例", "party": "采购方", "reviewer_id": reviewer_id},
            files={"file": ("sample.docx", docx_bytes())})
        assert upload.status_code == 200, upload.text
        review_id, contract_id = upload.json()["review_id"], upload.json()["contract_id"]
        assert run_once()
        report = client.get(f"/api/reviews/{review_id}", headers=legal).json()
        assert report["status"] == "pending_legal"
        assert report["provenance"]["model"]
        assert len(report["provenance"]["prompt_sha256"]["assess"]) == 64
        first_id = report["findings"][0]["id"]
        feedback_url = f"/api/reviews/{review_id}/findings/{first_id}/feedback"
        assert client.put(feedback_url, headers=owner,
            json={"labels": ["correct"]}).status_code == 403
        assert client.put(feedback_url, headers=other,
            json={"labels": ["correct"]}).status_code == 404
        assert client.put(feedback_url, headers=legal,
            json={"labels": ["correct", "false_positive"]}).status_code == 422
        assert client.put(feedback_url, headers=legal,
            json={"labels": ["correct"], "note": "付款定位准确"}).status_code == 200
        added = client.post(f"/api/reviews/{review_id}/findings", headers=legal,
            json={"category": "保密", "severity": "medium", "reason": "需补充保密期限",
                  "suggestion": "约定保密义务期限"})
        assert added.status_code == 200, added.text
        with SessionLocal() as db:
            assert db.scalar(select(FindingFeedback).where(
                FindingFeedback.finding_id == added.json()["id"])).labels == ["missed"]
            runs = db.scalars(select(ReviewRun).where(ReviewRun.review_id == review_id)).all()
            assert len(runs) == 1 and runs[0].status == "completed"
            original_passage_ids = [p.id for p in db.scalars(select(Passage).where(
                Passage.contract_id == contract_id)).all()]
        report = client.get(f"/api/reviews/{review_id}", headers=legal).json()
        for finding in report["findings"]:
            if finding["status"] == "pending":
                response = client.put(
                    f"/api/reviews/{review_id}/findings/{finding['id']}", headers=legal,
                    json={"severity": finding["severity"], "status": "confirmed",
                          "reason": finding["reason"], "suggestion": finding["suggestion"],
                          "reviewer_note": "已核对"})
                assert response.status_code == 200, response.text
        assert client.post(f"/api/reviews/{review_id}/publish", headers=legal).status_code == 200
        original_report = client.get(f"/api/reviews/{review_id}", headers=owner).json()
        assert original_report["status"] == "published"
        assert original_report["findings"][0]["feedback_labels"] == ["correct"]

        case = client.post("/api/evaluations/cases", headers=admin,
                           json={"review_id": review_id})
        assert case.status_code == 200, case.text
        case_id = case.json()["id"]
        summary = client.get("/api/evaluations/feedback-summary", headers=admin).json()
        assert summary["labels"]["correct"] >= 1
        assert summary["labels"]["missed"] >= 1
        assert client.get("/api/evaluations/feedback-summary", headers=owner).status_code == 403
        assert client.post("/api/evaluations/cases", headers=admin,
                           json={"review_id": review_id}).status_code == 409
        assert client.post(f"/api/evaluations/cases/{case_id}/runs", headers=owner).status_code == 403
        assert client.get("/api/evaluations/cases", headers=foreign_admin).json() == []

        first_run = client.post(f"/api/evaluations/cases/{case_id}/runs", headers=admin)
        assert first_run.status_code == 200, first_run.text
        assert run_once()
        first_detail = client.get(f"/api/evaluations/runs/{first_run.json()['id']}",
                                  headers=admin).json()
        assert first_detail["status"] == "completed", first_detail
        assert first_detail["metrics"]["missed"] >= 1
        assert first_detail["metrics"]["matched"] >= 1
        assert client.get(f"/api/evaluations/runs/{first_run.json()['id']}",
                          headers=foreign_admin).status_code == 404

        rule = client.get("/api/rules", headers=admin).json()
        if not rule:
            created_rule = client.post("/api/rules", headers=admin,
                json={"category": "付款", "instruction": "核对付款条件", "active": True})
            assert created_rule.status_code == 200
            rule = client.get("/api/rules", headers=admin).json()
        target = rule[0]
        changed = client.put(f"/api/rules/{target['id']}", headers=admin,
            json={"category": target["category"],
                  "instruction": target["instruction"] + "；评测版本二",
                  "active": target["active"]})
        assert changed.status_code == 200
        second_run = client.post(f"/api/evaluations/cases/{case_id}/runs", headers=admin)
        assert second_run.status_code == 200, second_run.text
        assert run_once()
        second_detail = client.get(f"/api/evaluations/runs/{second_run.json()['id']}",
                                   headers=admin).json()
        assert second_detail["status"] == "completed"
        comparison_url=f"/api/evaluations/cases/{case_id}/compare?baseline={first_run.json()['id']}&candidate={second_run.json()['id']}"
        compared=client.get(comparison_url,headers=admin)
        assert compared.status_code==200,compared.text
        assert compared.json()['metrics_comparable'] is True
        assert compared.json()['configuration_changed']['rules'] is True
        assert compared.json()['baseline']['telemetry']['stages']
        assert client.get(comparison_url,headers=foreign_admin).status_code==404
        assert client.get(comparison_url,headers=owner).status_code==403
        assert client.get(f"/api/evaluations/cases/{case_id}/compare?baseline={first_run.json()['id']}&candidate={first_run.json()['id']}",headers=admin).status_code==422
        assert first_detail["expected_findings"] == second_detail["expected_findings"]
        assert first_detail["provenance"]["rules"] != second_detail["provenance"]["rules"]
        assert client.get(f"/api/reviews/{review_id}", headers=owner).json()["findings"] == original_report["findings"]
        with SessionLocal() as db:
            assert [p.id for p in db.scalars(select(Passage).where(
                Passage.contract_id == contract_id)).all()] == original_passage_ids

    from backend.models import EvaluationRun

    with SessionLocal.begin() as db:
        historical_run = db.get(EvaluationRun, first_run.json()["id"])
        historical_metrics = {**historical_run.metrics, "metric_version": 2}
        historical_run.metrics = historical_metrics

    with TestClient(app) as restarted_client:
        comparison = restarted_client.get(comparison_url, headers=admin).json()
        assert comparison["baseline"]["metrics"] == historical_metrics
        assert comparison["metrics_comparable"] is False
        assert comparison["deltas"] == {}


def test_evaluation_compares_approved_citation_versions():
    from backend.evaluation import score_findings

    expected = [{"category": "付款", "severity": "medium", "quote": "验收后付款",
                 "locator": "第3段", "evidence_refs": [{"document_id": "guide",
                    "version": "v1", "locator": "第9段"}]}]
    correct = [{"category": "付款", "severity": "medium", "quote": "验收后付款",
                "locator": "第3段", "evidence": [{"document_id": "guide",
                   "version": "v1", "locator": "第9段"}]}]
    changed_source = [{**correct[0], "evidence": [{"document_id": "guide",
                       "version": "v2", "locator": "第9段"}]}]
    assert score_findings(expected, correct)["citation_reference_matches"] == 1
    result = score_findings(expected, changed_source)
    assert result["matched"] == 1
    assert result["citation_reference_cases"] == 1
    assert result["citation_reference_matches"] == 0


def test_shorter_valid_excerpt_is_not_a_quote_mismatch():
    from backend.evaluation import score_findings

    expected = [{"category": "保密", "severity": "medium", "locator": "第17段",
                 "quote": "甲方承担保密义务。乙方不承担保密义务。"}]
    predicted = [{"category": "保密", "severity": "high", "locator": "第17段",
                  "quote": "乙方不承担保密义务。"}]
    metrics = score_findings(expected, predicted)
    assert metrics["quote_mismatch"] == 0
    assert metrics["severity_mismatch"] == 1
    assert metrics["extra_findings"] == 0


@pytest.mark.parametrize(("candidate_quote", "expected_matches"), [
    ("未通过验收时，乙方应退回已收款项。", 0),
    (None, 0),
    ("收到合规发票后三十日内付款", 1),
    ("甲方应在收到合规发票后三十日内付款。", 1),
])
def test_pdf_page_alone_cannot_match_payment_findings(candidate_quote, expected_matches):
    from backend.evaluation import compare_findings, score_findings

    expected = {"category": "付款", "severity": "high", "locator": "第2页",
                "quote": "甲方应在收到合规发票后三十日内付款。"}
    candidate = {**expected, "quote": candidate_quote}

    metrics = score_findings([expected], [candidate])
    assert metrics["matched"] == expected_matches
    assert metrics["missed"] == metrics["extra_findings"] == 1 - expected_matches
    changes = compare_findings([expected], [candidate])["counts"]
    assert changes["new"] == changes["not_reproduced"] == 1 - expected_matches
