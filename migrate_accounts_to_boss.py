#!/usr/bin/env python3
"""把本地账号库中的账号 owner 迁移到 boss 名下。

处理两种情况:
- 有 gameUid 的普通账号: 用 cok_accounts.save_account(owner=boss_uid) 合并写入
- 没有 gameUid 的特殊账号(如 .bag): 直接修改 JSON 文件里的 owner 字段
"""
import sys, os, json, secrets
sys.path.insert(0, '/root/cok-deploy/cok/core')

import cok_platform
import cok_accounts

cok_platform.init()

boss_row = cok_platform.user_get('boss')
if not boss_row:
    print('ERROR: boss 用户不存在')
    sys.exit(1)
boss_uid = boss_row['uid']
print('boss uid:', boss_uid)

accs = cok_accounts.list_accounts()
print('总账号数:', len(accs))

migrated = 0
already = 0
skipped = 0
failed = 0

for a in accs:
    key = a.get('key')
    cur_owner = a.get('owner') or ''
    if cur_owner == boss_uid:
        print('  已属 boss:', key)
        already += 1
        continue

    game_uid = a.get('gameUid') or ''
    if game_uid:
        # 普通账号: 用 save_account 合并写入
        full = cok_accounts.get_account(key) or {}
        full['owner'] = boss_uid
        try:
            ok = cok_accounts.save_account(full, owner=boss_uid)
            if ok:
                print('  迁移(save):', key, '| 原 owner=', repr(cur_owner), '-> boss')
                migrated += 1
            else:
                print('  失败(save):', key)
                failed += 1
        except Exception as e:
            print('  异常(save):', key, '|', e)
            failed += 1
    else:
        # 没有 gameUid 的特殊账号: 直接改 JSON 文件里的 owner
        acc_path = cok_accounts._account_path(key)
        if not os.path.exists(acc_path):
            print('  跳过(文件不存在):', key)
            skipped += 1
            continue
        try:
            with open(acc_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            data['owner'] = boss_uid
            with open(acc_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            print('  迁移(直接改文件):', key, '| 原 owner=', repr(cur_owner), '-> boss')
            migrated += 1
        except Exception as e:
            print('  异常(直接改文件):', key, '|', e)
            failed += 1

print('完成: 新迁移', migrated, '个, 已属 boss', already, '个, 跳过', skipped, '个, 失败', failed, '个')
