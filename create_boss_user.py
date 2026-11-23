import sys
import os
import secrets

sys.path.insert(0, '/root/cok-deploy/cok/core')

import cok_platform
import cok_users

cok_platform.init()

username = 'boss'
pwd = 'Zym22692762$$'

if cok_platform.user_get(username):
    print('boss 已存在，跳过')
else:
    pwd_hash, salt = cok_users.hash_password(pwd)
    uid = 'u-' + secrets.token_hex(8)
    ok = cok_platform.user_add(username, uid, pwd_hash, salt, role='admin')
    print('boss 创建结果:', ok, 'uid:', uid)
    if ok:
        try:
            cok_platform.conn().execute(
                "UPDATE users SET must_change_pwd=1 WHERE username=?", (username,))
            cok_platform.conn().commit()
            print('已标记 must_change_pwd=1')
        except Exception as e:
            print('标记 must_change_pwd 失败:', e)

# 列出所有用户
cur = cok_platform.conn().execute('select username, role, must_change_pwd from users')
for row in cur.fetchall():
    print(row)
