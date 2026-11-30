#!/bin/bash
# 只读: 对比"设置文件 automation-settings.json"里的 mallAutoBuy vs DB。
# 目的: 判断自动购买配置到底落在文件还是 DB, 以及是否因"读 DB 优先、DB 为空"
#       导致文件里的配置被忽略。不改任何东西。
DATA=/root/cok-deploy/cok/data
echo "===== 账号数据目录下的设置文件 ====="
find "$DATA" -name 'automation-settings.json' -o -name 'web-settings.json' 2>/dev/null | while read f; do
  echo
  echo "--- $f  (mtime=$(date -r "$f" '+%m-%d %H:%M' 2>/dev/null)) ---"
  # 只抽 mallAutoBuy 这一段(python 解析, 容错)
  python3 - "$f" <<'PY'
import json,sys
try:
    s=json.load(open(sys.argv[1],encoding="utf-8"))
except Exception as e:
    print("  解析失败:",e); sys.exit()
mab=s.get("mallAutoBuy")
if not mab:
    print("  mallAutoBuy = 空/无 (%r)"%(mab,)); sys.exit()
for mid,items in mab.items():
    if not isinstance(items,list): 
        print("  商城",mid,"异常",items); continue
    en=[it.get("targetId") for it in items if it.get("enabled")]
    print("  商城 %s: 共 %d 项, 启用 %d 项 %s"%(mid,len(items),len(en),en[:10]))
PY
done

echo
echo "===== 这些账号的数据目录(确认 account_key -> 目录) ====="
ls -la "$DATA" | grep -E '^d' | awk '{print $NF}' | grep -E '^[0-9]{10,}' | head
