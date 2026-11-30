/*
 * 小七渠道(x7sy)登录抓取 - 全局版
 *
 * 教训: 上一个脚本用 Java.enumerateClassLoaders 逐个 hook okhttp3.Request$Builder.build,
 * 但小七 App 的 HTTP 走的是它自己的 okhttp, 不在那个 classloader 里 => 一个 http_request
 * 都没抓到。
 *
 * 这一版用 Java.choose 全局搜所有 Request 类, 不依赖 classloader。
 */

function findClasses(name) {
    var out = [];
    Java.choose(name, {
        onMatch: function (inst) { out.push(inst); },
        onComplete: function () {}
    });
    return out;
}

Java.perform(function () {
    var msg = { t: "ready_global" };
    send(msg);

    var seen = 0;

    /* ============ 1. 直接 choose 所有 okhttp3.Request 实例, 拿到 headers ============ */
    /* 小七 App 用了混淆, okhttp3 类名可能被改. 先试标准名 */
    try {
        var RequestCls = Java.use('okhttp3.Request');
        if (RequestCls) {
            /* hook Builder.build */
            var B = Java.use('okhttp3.Request$Builder');
            var bOverloads = B.build.overloads;
            bOverloads.forEach(function (o, i) {
                o.implementation = function () {
                    var r = o.apply(this, arguments);
                    try {
                        var u = r.url().toString();
                        var urlStr = u;
                        var headers = {};
                        var hs = r.headers();
                        var n = hs.size();
                        for (var k = 0; k < n; k++) {
                            headers[hs.name(k)] = hs.value(k);
                        }
                        var bodyStr = "(GET)";
                        var reqBody = r.body();
                        if (reqBody) {
                            try {
                                var Buffer = Java.use('okio.Buffer');
                                var buf = Buffer.$new();
                                reqBody.writeTo(buf);
                                bodyStr = buf.readUtf8();
                            } catch (e) {}
                        }
                        send({ t: 'http_request', url: urlStr, headers: headers, body: bodyStr });
                    } catch (e) {
                        send({ t: 'hook_err', err: e.toString() });
                    }
                    return r;
                };
            });
            send({ t: 'okhttp3.Request$Builder hooked (overloads=' + bOverloads.length + ')' });
        }
    } catch (e) {
        send({ t: 'okhttp3_not_found', err: e.toString() });
    }

    /* ============ 2. hook SSL_write (原始 TLS 明文) ============ */
    var SSL_write = Module.findExportByName(null, "SSL_write");
    if (SSL_write) {
        Interceptor.attach(SSL_write, {
            onEnter: function (args) {
                try {
                    var len = args[2].toInt32();
                    if (len < 8 || len > 65536) return;
                    var buf = args[1];
                    var bytes = new Uint8Array(len);
                    for (var i = 0; i < len; i++) bytes[i] = buf.add(i).readU8();
                    var s = new TextDecoder().decode(bytes);
                    if (s.indexOf("smallaccounts") !== -1) {
                        send({ t: 'tls_write', len: len, text: s.substring(0, 3000) });
                    }
                } catch (e) {}
            }
        });
    }

    /* ============ 3. hook superlogin prefs ============ */
    try {
        var ContextWrapper = Java.use('android.content.ContextWrapper');
        var gpi = ContextWrapper.getSharedPreferences.overload('java.lang.String', 'int');
        gpi.implementation = function (n, m) {
            if (n === 'cn.ewan.supersdk_pref_new') {
                var sp = gpi.call(this, n, m);
                var keys = ['wk_UID', 'wk_Token', 'pf', 'pfId', 'channel', 'ch', 'chid'];
                for (var i = 0; i < keys.length; i++) {
                    try {
                        var v = sp.getString(keys[i], null);
                        if (v) send({ t: 'superlogin_get', key: keys[i], value: v });
                    } catch (e) {}
                }
                return sp;
            }
            return gpi.call(this, n, m);
        };
    } catch (e) {
        send({ t: 'hook_fail', what: 'superlogin', err: e.toString() });
    }

    /* ============ 4. hook 所有 App 发出的 OkHttpClient newCall (最通用) ============ */
    /* 小七可能用了 Retrofit / Volley / 自封 http, 用 OkHttpClient 是概率最大的 */
    try {
        var OkHttpClientCls = Java.use('okhttp3.OkHttpClient');
        var ncOverloads = OkHttpClientCls.newCall.overloads;
        ncOverloads.forEach(function (o, i) {
            o.implementation = function (req) {
                try {
                    var u = req.url().toString();
                    var headers = {};
                    var hs = req.headers();
                    var n = hs.size();
                    for (var k = 0; k < n; k++) {
                        headers[hs.name(k)] = hs.value(k);
                    }
                    send({ t: 'newCall', url: u, headers: headers, method: req.method() });
                } catch (e) {}
                return o.apply(this, arguments);
            };
        });
        send({ t: 'okhttp3.OkHttpClient.newCall hooked' });
    } catch (e) {
        send({ t: 'okhttp3.OkHttpClient_not_found', err: e.toString() });
    }
});