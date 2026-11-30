// 小七渠道（x7sy）：SDKFactory（登录流程编排）+ SuperSDK 账号转换（最薄一层）
// 挂真机 X7SDK 通道进 COK 渠道包（com.hcg.cok.ewanqf.x7sy），边点边抓
//   1) 小七 SDK 登录（账号密码 / 游客 / 免密）→ _onLoginStep 逐跳记录（这一步在大登录回调里）
//   2) 调 cn.ewan.supersdk 的登录/账号转换 → hook 它的**入参/返回**，看小七身份怎么换成 eWan 身份
//      （账号转换域名在加固壳里 —— 那层 hook 不到，但上层调用拿得到入参和返回，够还原协议）
//   3) 两个通道同名 gateway.* 的统一 provider（X7SDK vs SuperSDK 谁是真正的身份来源）
'use strict';

// gateway.net.* 是 X7SDK 和 cn.ewan.supersdk 都注册的 provider（同名同签名）。
// 只在 cn.ewan.supersdk 那一侧打印（调用方 = 真正在用的实现）。
function hookX7Provider() {
  var target = 'cn.ewan.supersdk.b.b';
  Java.perform(function () {
    try {
      var B = Java.use(target);
      B.gateway_net_operate_2.overloads.forEach(function (ov) {
        ov.implementation = function () {
          var ret = ov.apply(this, arguments);
          try { console.log('[X7Provider/' + target + '] gateway_net_operate_2 入参=' + JSON.stringify(arguments[0]) + ' 返回=' + ret); } catch (_) {}
          return ret;
        };
      });
      B.gateway_net_fresh_2.implementation = function () {
        var ret = this.gateway_net_fresh_2.apply(this, arguments);
        try { console.log('[X7Provider/' + target + '] gateway_net_fresh_2 返回=' + ret); } catch (_) {}
        return ret;
      };
      console.log('[X7Provider] hooked ' + target);
    } catch (e) { console.log('[X7Provider] hook 失败: ' + e); }
  });
}

// —— SuperSDK（cn.ewan.supersdk）：账号转换 / 登录接口 ——
function hookSupersdk() {
  Java.perform(function () {
    // 入口类（登录、初始化、账号转换的编排）
    var entryClasses = ['cn.ewan.supersdk.SP', 'cn.ewan.supersdk.SuperSDKManager',
      'cn.ewan.supersdk.ap', 'cn.ewan.supersdk.aq'];
    entryClasses.forEach(function (cn) {
      try {
        var clazz = Java.use(cn);
        var methods = clazz.class.getDeclaredMethods();
        methods.forEach(function (m) {
          var mn = m.getName();
          // 只关心登录/账号转换/初始化相关
          if (!/login|Login|account|Account|init|Init|switch|Switch|convert/i.test(mn)) return;
          try {
            clazz[mn].overloads.forEach(function (ov) {
              ov.implementation = function () {
                var ret = ov.apply(this, arguments);
                console.log('[SuperSDK] ' + cn + '.' + mn + ' 入参=' + safeJson(arguments) + ' 返回=' + safeJson(ret));
                return ret;
              };
            });
          } catch (_) {}
        });
      } catch (e) {}
    });

    // —— 最薄一层：SuperSDK 网络层（cn.ewan.supersdk.a.e.c.f + cn.ewan.supersdk.a.e.c.j）——
    // 账号转换/登录的 HTTP 请求走这里（账号转换域名在加固壳 native 里，但请求由 Java 侧发出）
    // 抓这两个类所有方法：入参 + 返回，能拿到请求 URL / body / 响应（账号转换的真正协议）。
    var netClasses = ['cn.ewan.supersdk.a.e.c.f', 'cn.ewan.supersdk.a.e.c.j',
      'cn.ewan.supersdk.a.e.c.d', 'cn.ewan.supersdk.a.e.c.g'];
    netClasses.forEach(function (cn) {
      try {
        var clazz = Java.use(cn);
        clazz.class.getDeclaredMethods().forEach(function (m) {
          var mn = m.getName();
          try {
            clazz[mn].overloads.forEach(function (ov) {
              ov.implementation = function () {
                var ret = ov.apply(this, arguments);
                var args = safeJson(arguments), r = safeJson(ret);
                if (args !== '[]' || (r && r !== 'null' && r !== '[]')) {
                  console.log('[SuperSDK-net] ' + cn + '.' + mn + ' 入参=' + args + ' 返回=' + r);
                }
                return ret;
              };
            });
          } catch (_) {}
        });
      } catch (e) {}
    });
  });
}

// 安全 JSON 化（安卓对象可能不是简单类型）
function safeJson(obj) {
  try {
    if (obj === null || obj === undefined) return '' + obj;
    if (typeof obj === 'string' || typeof obj === 'number' || typeof obj === 'boolean') return JSON.stringify(obj);
    if (Array.isArray(obj)) return JSON.stringify(obj);
    if (obj.$className && /HashMap|Array|List|String/.test(obj.$className)) return '' + obj;
    return '' + obj;
  } catch (e) { return '<unprintable>'; }
}

Java.perform(function () {
  hookX7Provider();
  hookSupersdk();
  console.log('[x7-capture] 就绪。请在 App 里点【登录】。');
});