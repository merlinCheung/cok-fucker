#!/usr/bin/env python3
"""重构 cok_engine.py: 将积分商城自动购买改为通用商城系统。"""
path = "/Users/a1234/workspace/me/cok/cok/core/cok_engine.py"
with open(path, "r", encoding="utf-8") as f:
    src = f.read()

# 1. 替换 _score_view：移除 autoBuy/autoBuyItems/buyable 相关字段
old_score_view = '''            "autoClaim": bool(self.settings.get("scoreAutoClaim", False)),
            # 积分商城自动购买配置(给页面编辑)
            "autoBuy": bool(self.settings.get("scoreAutoBuy", False)),
            "autoBuyItems": [dict(it) for it in (self.score_auto_buy or [])],
            # 当前商城可购买商品列表(供页面配置)
            "buyable": (self.score_buyable or {}).get("goods") or [],
            "buyableMonthIntegral": (self.score_buyable or {}).get("monthIntegral"),
            "buyableError": (self.score_buyable or {}).get("error"),
        }'''
new_score_view = '''            "autoClaim": bool(self.settings.get("scoreAutoClaim", False)),
        }'''
assert old_score_view in src, "score_view 匹配失败"
src = src.replace(old_score_view, new_score_view)

# 2. 替换 _score_auto_buy_tick + _today_str 为 _mall_tick + _mall_view + _today_str
start_marker = "    def _score_auto_buy_tick(self, client=None):"
end_marker = "    # ---------------- 联盟(科技/任务板/捐献/使命/商店) ----------------"
start_idx = src.index(start_marker)
end_idx = src.index(end_marker)
new_block = '''    def _mall_tick(self, client=None):
        """商城自动购买定时 tick: 遍历所有已配置自动购买的商城/商品,
        按日/周/月周期去重，只在未达上限且价格未超 maxPrice 时购买。

        复用当前连接，不额外占号。
        """
        cli = client or self.daemon.client
        if cli is None:
            return
        if not self.mall_auto_buy:
            return
        now = int(time.time())
        today = self._today_str()
        acted = []
        for mall_id, items in (self.mall_auto_buy or {}).items():
            enabled_items = [it for it in items if it.get("enabled")]
            if not enabled_items:
                continue
            # 先读一次该商城商品
            try:
                st = cok_mall.list_mall(cli, mall_id)
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.mall_states[mall_id] = {"ok": False, "error": str(e)[:160]}
                continue
            if not st.get("ok"):
                with self.lock:
                    self.mall_states[mall_id] = st
                continue
            with self.lock:
                self.mall_states[mall_id] = st
            for it in enabled_items:
                target_id = str(it.get("targetId") or "")
                if not target_id:
                    continue
                period = str(it.get("period") or "daily")
                max_price = it.get("maxPrice")
                # 去重: 同一商城+商品+周期内已买过就不再买
                last_key = "mall_buy_%s_%s" % (mall_id, target_id)
                last = getattr(self, last_key, None)
                if last:
                    last_day = last.get("day", "")
                    last_period = last.get("period", period)
                    if last_period == period and last_day == today:
                        continue
                # 找商品
                goods = None
                for g in st.get("goods") or []:
                    if str(g.get("targetId")) == target_id:
                        goods = g
                        break
                if not goods:
                    acted.append("商城 %s 商品 %s 未找到" % (mall_id, target_id))
                    continue
                # 服务端上限
                already = int(goods.get("alreadyBuyTimes") or 0)
                limit = int(goods.get("buyTimes") or 0)
                if limit and already >= limit:
                    acted.append("商城 %s 商品 %s 已达上限(%d/%d)" % (mall_id, target_id, already, limit))
                    continue
                # 价格上限
                price = goods.get("price")
                if max_price is not None and price is not None:
                    try:
                        if float(price) > float(max_price):
                            acted.append("商城 %s 商品 %s 价格%s超过上限%s，跳过" % (mall_id, target_id, price, max_price))
                            continue
                    except (TypeError, ValueError):
                        pass
                # 执行购买
                r = cok_mall.buy_mall_item(cli, mall_id, target_id,
                                           num=int(it.get("num") or 1),
                                           force_buy=int(it.get("forceBuy") or 0))
                if r.get("ok"):
                    acted.append("商城 %s 已购买 %s(%s) ×%d，花费%s" % (
                        mall_id, goods.get("name") or target_id, target_id,
                        int(it.get("num") or 1), r.get("costNum") or "?"))
                    setattr(self, last_key, {"day": today, "period": period})
                else:
                    acted.append("商城 %s 购买 %s 失败: %s" % (
                        mall_id, target_id, r.get("errorCode") or r.get("error") or "未知"))
        if acted:
            note = "; ".join(acted)
            self.daemon.emit("mall_auto_buy", {"note": note})
            with self.lock:
                self.mall_auto_buy_last_note = note
                self.mall_auto_buy_last_at = now

    def _mall_view(self):
        """商城给页面用的视图: 所有商城状态 + 自动购买配置。"""
        states = {}
        for mid, st in (self.mall_states or {}).items():
            states[mid] = dict(st or {})
        auto = {}
        for mid, items in (self.mall_auto_buy or {}).items():
            auto[mid] = [dict(it) for it in items]
        return {
            "states": states,
            "auto": auto,
            "last_note": getattr(self, "mall_auto_buy_last_note", "") or "",
            "last_at": getattr(self, "mall_auto_buy_last_at", 0) or 0,
            "malls": {mid: meta for mid, meta in cok_mall.MALLS.items()},
        }

    def _today_str(self):
        """按服务器日期(北京时间)返回今天字符串，用于日/周/月去重。"""
        lt = time.localtime(time.time() + 8 * 3600)
        return time.strftime("%Y-%m-%d", lt)

'''
src = src[:start_idx] + new_block + src[end_idx:]

# 3. 在 _poll_once 中替换 _score_auto_buy_tick 调用为 _mall_tick
old_tick_call = '''        # 积分商城: 自动购买(按用户勾选的商品、周期购买)
        self.phase = "积分商城购买"
        self._safe_tick(self._score_auto_buy_tick)'''
new_tick_call = '''        # 商城: 自动购买(按用户勾选的商品、周期购买)
        self.phase = "商城自动购买"
        self._safe_tick(self._mall_tick)'''
assert old_tick_call in src, "tick 调用匹配失败"
src = src.replace(old_tick_call, new_tick_call)

# 4. 替换 score action 中的 list-buy/buy/set-auto-buy 为 mall 统一接口
old_list_buy = '''            if sub == "list-buy":
                # 读取积分商城所有可购买商品(供页面配置自动购买)
                st = cok_scoremall.list_buyable(cli)
                with self.lock:
                    self.score_buyable = st if isinstance(st, dict) else {}
                return {"ok": bool(st.get("ok")),
                        "goods": st.get("goods") or [],
                        "monthIntegral": st.get("monthIntegral"),
                        "curStar": st.get("curStar"),
                        "error": st.get("error"),
                        "errorCode": st.get("errorCode"),
                        "view": self._score_view()}'''
new_list_buy = '''            if sub == "list-malls":
                # 读取所有商城商品(供页面配置自动购买)
                results = {}
                for mid in cok_mall.MALLS:
                    st = cok_mall.list_mall(cli, mid)
                    results[mid] = st
                    with self.lock:
                        self.mall_states[mid] = st if isinstance(st, dict) else {}
                return {"ok": True, "malls": results, "view": self._mall_view()}'''
assert old_list_buy in src, "list-buy 匹配失败"
src = src.replace(old_list_buy, new_list_buy)

old_buy = '''            if sub == "buy":
                # 手动购买单个商品
                target_id = body.get("targetId")
                if not target_id:
                    return {"ok": False, "error": "缺少 targetId"}
                num = int(body.get("num") or 1)
                r = cok_scoremall.buy_item(cli, target_id, num=num, force_buy=int(body.get("forceBuy") or 0))
                if r.get("ok"):
                    self.daemon.emit("score_buy", {"note": "手动购买 %s" % target_id})
                # 重读商城状态
                try:
                    st = cok_scoremall.list_buyable(cli)
                    with self.lock:
                        self.score_buyable = st if isinstance(st, dict) else {}
                except Exception as e:
                    _quiet(e, "积分商城购买后重读")
                return {"ok": bool(r.get("ok")),
                        "errorCode": r.get("errorCode"),
                        "error": r.get("error"),
                        "errorText": self._err_text(r.get("errorCode")),
                        "goodsObj": r.get("goodsObj"),
                        "currObj": r.get("currObj"),
                        "view": self._score_view()}'''
new_buy = '''            if sub == "buy-mall":
                # 手动购买单个商城商品
                mall_id = body.get("mallId")
                target_id = body.get("targetId")
                if not mall_id or not target_id:
                    return {"ok": False, "error": "缺少 mallId 或 targetId"}
                num = int(body.get("num") or 1)
                r = cok_mall.buy_mall_item(cli, mall_id, target_id, num=num,
                                           force_buy=int(body.get("forceBuy") or 0))
                if r.get("ok"):
                    self.daemon.emit("mall_buy", {"note": "手动购买 mall %s target %s" % (mall_id, target_id)})
                # 重读该商城状态
                try:
                    st = cok_mall.list_mall(cli, mall_id)
                    with self.lock:
                        self.mall_states[mall_id] = st if isinstance(st, dict) else {}
                except Exception as e:
                    _quiet(e, "商城购买后重读")
                return {"ok": bool(r.get("ok")),
                        "errorCode": r.get("errorCode"),
                        "error": r.get("error"),
                        "errorText": self._err_text(r.get("errorCode")),
                        "goodsObj": r.get("goodsObj"),
                        "currObj": r.get("currObj"),
                        "view": self._mall_view()}'''
assert old_buy in src, "buy 匹配失败"
src = src.replace(old_buy, new_buy)

old_set_auto_buy = '''            if sub == "set-auto-buy":
                # 保存自动购买配置: [{targetId,name,period,maxPrice,num,enabled}]
                items = body.get("items") or []
                if not isinstance(items, list):
                    return {"ok": False, "error": "items 必须是数组"}
                clean = []
                for it in items:
                    tid = str(it.get("targetId") or "").strip()
                    if not tid:
                        continue
                    clean.append({
                        "targetId": tid,
                        "name": str(it.get("name") or ""),
                        "period": str(it.get("period") or "daily"),
                        "maxPrice": it.get("maxPrice"),
                        "num": int(it.get("num") or 1),
                        "forceBuy": int(it.get("forceBuy") or 0),
                        "enabled": bool(it.get("enabled", False)),
                    })
                self.settings["scoreAutoBuy"] = bool(body.get("enabled", False))
                self.score_auto_buy = clean
                return {"ok": True, "autoBuy": bool(self.settings.get("scoreAutoBuy")),
                        "items": clean}'''
new_set_auto_buy = '''            if sub == "set-mall-auto-buy":
                # 保存自动购买配置: {mallId: [{targetId,name,period,maxPrice,num,enabled}]}
                cfg = body.get("config") or {}
                if not isinstance(cfg, dict):
                    return {"ok": False, "error": "config 必须是对象 {mallId: [items]}"}
                clean = {}
                for mid, items in cfg.items():
                    if not isinstance(items, list):
                        continue
                    clean_items = []
                    for it in items:
                        tid = str(it.get("targetId") or "").strip()
                        if not tid:
                            continue
                        clean_items.append({
                            "targetId": tid,
                            "name": str(it.get("name") or ""),
                            "period": str(it.get("period") or "daily"),
                            "maxPrice": it.get("maxPrice"),
                            "num": int(it.get("num") or 1),
                            "forceBuy": int(it.get("forceBuy") or 0),
                            "enabled": bool(it.get("enabled", False)),
                        })
                    clean[mid] = clean_items
                self.mall_auto_buy = clean
                return {"ok": True, "config": clean, "view": self._mall_view()}'''
assert old_set_auto_buy in src, "set-auto-buy 匹配失败"
src = src.replace(old_set_auto_buy, new_set_auto_buy)

# 5. 在 action 分发中添加 act == "mall" 分支（在 score 分支之后，locate 之前）
old_locate = '''            return {"ok": False, "error": "未知积分商城操作 %r" % sub}
        if act == "locate":'''
new_locate = '''            return {"ok": False, "error": "未知积分商城操作 %r" % sub}
        if act == "mall":
            # 商城统一接口: 读取/购买/配置自动购买
            cli = self.daemon.client
            if cli is None:
                return {"ok": False, "error": "还没有连接游戏服"}
            sub = body.get("op") or "read"
            if sub == "list-malls":
                results = {}
                for mid in cok_mall.MALLS:
                    st = cok_mall.list_mall(cli, mid)
                    results[mid] = st
                    with self.lock:
                        self.mall_states[mid] = st if isinstance(st, dict) else {}
                return {"ok": True, "malls": results, "view": self._mall_view()}
            if sub == "buy-mall":
                mall_id = body.get("mallId")
                target_id = body.get("targetId")
                if not mall_id or not target_id:
                    return {"ok": False, "error": "缺少 mallId 或 targetId"}
                num = int(body.get("num") or 1)
                r = cok_mall.buy_mall_item(cli, mall_id, target_id, num=num,
                                           force_buy=int(body.get("forceBuy") or 0))
                if r.get("ok"):
                    self.daemon.emit("mall_buy", {"note": "手动购买 mall %s target %s" % (mall_id, target_id)})
                try:
                    st = cok_mall.list_mall(cli, mall_id)
                    with self.lock:
                        self.mall_states[mall_id] = st if isinstance(st, dict) else {}
                except Exception as e:
                    _quiet(e, "商城购买后重读")
                return {"ok": bool(r.get("ok")),
                        "errorCode": r.get("errorCode"),
                        "error": r.get("error"),
                        "errorText": self._err_text(r.get("errorCode")),
                        "goodsObj": r.get("goodsObj"),
                        "currObj": r.get("currObj"),
                        "view": self._mall_view()}
            if sub == "set-mall-auto-buy":
                cfg = body.get("config") or {}
                if not isinstance(cfg, dict):
                    return {"ok": False, "error": "config 必须是对象 {mallId: [items]}"}
                clean = {}
                for mid, items in cfg.items():
                    if not isinstance(items, list):
                        continue
                    clean_items = []
                    for it in items:
                        tid = str(it.get("targetId") or "").strip()
                        if not tid:
                            continue
                        clean_items.append({
                            "targetId": tid,
                            "name": str(it.get("name") or ""),
                            "period": str(it.get("period") or "daily"),
                            "maxPrice": it.get("maxPrice"),
                            "num": int(it.get("num") or 1),
                            "forceBuy": int(it.get("forceBuy") or 0),
                            "enabled": bool(it.get("enabled", False)),
                        })
                    clean[mid] = clean_items
                self.mall_auto_buy = clean
                return {"ok": True, "config": clean, "view": self._mall_view()}
            return {"ok": False, "error": "未知商城操作 %r" % sub}
        if act == "locate":'''
assert old_locate in src, "action 分发匹配失败"
src = src.replace(old_locate, new_locate)

with open(path, "w", encoding="utf-8") as f:
    f.write(src)

print("cok_engine.py 重构完成")
