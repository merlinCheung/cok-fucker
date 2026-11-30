#!/usr/bin/env python3
"""修改 boss 管理员密码"""
import sys
sys.path.insert(0, '/root/cok-deploy/cok/core')
import cok_platform
import cok_users

NEW_PASSWORD = '080809mina'

def main():
    # 检查用户是否存在
    user = cok_platform.user_get('boss')
    if not user:
        print('错误: boss 用户不存在', file=sys.stderr)
        sys.exit(1)

    print(f'当前 boss 用户: uid={user["uid"]}, role={user["role"]}')

    # 生成新密码哈希
    pwd, salt = cok_users.hash_password(NEW_PASSWORD)
    print(f'新密码: {NEW_PASSWORD}')
    print(f'新哈希: {pwd}')

    # 更新密码
    if not cok_platform.user_set_password('boss', pwd, salt):
        print('错误: 更新密码失败', file=sys.stderr)
        sys.exit(1)

    # 清除 must_change_pwd 标记
    try:
        conn = cok_platform.conn()
        conn.execute('UPDATE users SET must_change_pwd=0 WHERE username=?', ('boss',))
        conn.commit()
        print('已清除 must_change_pwd 标记')
    except Exception as e:
        print(f'警告: 清除 must_change_pwd 失败: {e}', file=sys.stderr)

    print('✓ 密码修改成功')
    print(f'  boss / {NEW_PASSWORD}')

if __name__ == '__main__':
    main()