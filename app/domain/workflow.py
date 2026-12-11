from .eligibility import active_thread, key, number, permits_hours
from .engine import evaluate
from .recheck import recheck_summary


def capture(payload, records, policy, context):
    name = key(payload.get('thread'),'咨询')
    data = payload.get('query')
    if not isinstance(data,dict) or 'thread' in data:
        raise ValueError('会话查询应由外层编号绑定')
    day = number(data.get('day'),'咨询日')
    existing = next((row for row in records if row['id'] == name),None)
    active = active_thread(records,name,context['actor'],day,policy)
    revision = number(payload.get('revision'),'上轮修订')
    if existing is not None and active is None or revision != (active['revision'] if active else 0):
        raise ValueError('咨询已过期、无权续写或回合改版')
    outcome = evaluate(dict(data,thread=name),records,policy,context)
    refs = {row['id']:row['citation']['revision'] for row in outcome['items']}
    row = {'id':name,'kind':'thread','owner':context['actor'],'revision':revision+1,'last_day':day,
           'slots':outcome['context'],'evidence':refs}
    return {'changes':[row],'response':{'thread':name,'revision':row['revision'],'next_fields':outcome['missing'],'citations':refs}}


def replace(payload,records):
    name = key(payload.get('permit'),'领证公告')
    row = next((row for row in records if row['id'] == name and row.get('kind') == 'permit'), None)
    revision = number(payload.get('revision'),'公告版号',1)
    if row is None or row['revision'] != revision:
        raise ValueError('公告版本已经变化')
    notice = key(payload.get('notice'),'签发凭证')
    if any(existing.get('notice') == notice for existing in records):
        raise ValueError('签发凭证已存在')
    hours = permits_hours(payload.get('hours'))
    # 每次签发都按“仍持本公告旧出处的不同团”计数：引用版号 <= 本次换版前
    # 现行版号的咨询都算旧出处，同一团跨越多版也只占一个名额。
    recheck = recheck_summary(records, name, revision)
    changed = dict(row, revision=revision+1, notice=notice, hours=hours)
    response = {'permit':name, 'notice':notice,
               'revision':changed['revision'], 'previous_revision':revision,
               **recheck}
    return {'changes':[changed], 'response':response}


def apply(command,payload,records,policy,context):
    if command == 'capture_turn':
        return capture(payload,records,policy,context)
    if command == 'replace_permit':
        return replace(payload,records)
    raise ValueError('未知领证咨询操作')
