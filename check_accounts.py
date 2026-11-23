#!/usr/bin/env python3
import sys, os, json
sys.path.insert(0, '/root/cok-deploy/cok/core')

import cok_accounts
accs = cok_accounts.list_accounts()
print('总账号数:', len(accs))
for a in accs:
    print(a.get('key'), '| owner=', repr(a.get('owner')), '| label=', a.get('label'))
