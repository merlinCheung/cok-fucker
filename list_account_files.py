#!/usr/bin/env python3
import os, sys
sys.path.insert(0, '/root/cok-deploy/cok/core')
import cok_accounts

acc_dir = cok_accounts.ACCOUNTS_DIR
print('ACCOUNTS_DIR:', acc_dir)
if os.path.isdir(acc_dir):
    for f in sorted(os.listdir(acc_dir)):
        print(' ', f)
