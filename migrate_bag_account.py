#!/usr/bin/env python3
"""把 136063574002223.bag 这个没有 gameUid 的特殊账号迁移到 boss 名下。"""
import sys, os, json
sys.path.insert(0, '/root/cok-deploy/cok/core')

import cok_platform

cok_platform.init()

boss_row = cok_platform.user_get('boss')
if not boss_row:
    print('ERROR: boss 用户不存在')
    sys.exit(1)
boss_uid = boss_row['uid']
print('boss uid:', boss_uid)

# 实际文件名是 136063574002223.bag.json (带 .json 后缀)
key = '136063574002223.bag'
acc_path = '/root/cok-deploy/cok/data/accounts/%s.json' % key
print('账号文件路径:', acc_path)

if not os.path.exists(acc_path):
    print('ERROR: 账号文件不存在:', acc_path)
    sys.exit(1)

with open(acc_path, 'r', encoding='utf-8') as f:
    data = json.load(f)

print('原 owner:', repr(data.get('owner')))
data['owner'] = boss_uid

with open(acc_path, 'w', encoding='utf-8') as f:
    json.dump(data, f, ensure_ascii=False, indent=1)

print('已更新 owner 为:', boss_uid)

# 验证
import cok_accounts
accs = cok_accounts.list_accounts()
for a in accs:
    print(' ', a.get('key'), '| owner=', repr(a.get('owner')))
