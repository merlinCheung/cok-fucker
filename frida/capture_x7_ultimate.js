/*
 * 小七渠道(x7sy)登录抓取 - 终极版
 *
 * 已知: okhttp3.Request$Builder 抓到了(parse.com 的请求), 但小七的 x7sy 请求
 *      没走 okhttp3 => 用的是 HttpURLConnection 或自封 socket.
 *
 * 这一版:
 * 1) 保留 okhttp3 hook(万一小七也有用)
 * 2) 加 hook java.net.URL.openConnection / HttpURLConnection
 * 3) 加 hook java.net.Socket (原始 socket)
 */

function sendEvent(obj) {
    send(obj);
}

Java.perform(function () {
    send({ t: "ready_ultimate" });

    /* ============ 1. okhttp3.Request$Builder ============ */
    try {
        var B = Java.use('okhttp3.Request$Builder');
        B.build.overloads.forEach(function (o) {
            o.implementation = function () {
                var r = o.apply(this, arguments);
                try {
                    var u = r.url().toString();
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
                    sendEvent({ t: 'http_request', url: u, headers: headers, body: bodyStr });
                } catch (e) {
                    sendEvent({ t: 'hook_err', err: e.toString() });
                }
                return r;
            };
        });
        send({ t: 'okhttp3 hooked' });
    } catch (e) {
        send({ t: 'okhttp3_not_found', err: e.toString() });
    }

    /* ============ 2. HttpURLConnection ============ */
    try {
        var URL = Java.use('java.net.URL');
        URL.openConnection.overloads.forEach(function (o) {
            o.implementation = function () {
                var conn = o.apply(this, arguments);
                try {
                    if (conn && conn.getClass().getName().indexOf('HttpURLConnection') !== -1) {
                        var hc = Java.cast(conn, Java.use('java.net.HttpURLConnection'));
                        var url = hc.getURL().toString();
                        var method = hc.getRequestMethod();
                        var headers = {};
                        try {
                            var hs = hc.getRequestProperties();
                            var it = hs.entrySet().iterator();
                            while (it.hasNext()) {
                                var entry = Java.cast(it.next(), Java.use('java.util.Map$Entry'));
                                headers[entry.getKey()] = entry.getValue();
                            }
                        } catch (e) {}
                        sendEvent({ t: 'httpurlconn', url: url, method: method, headers: headers });
                    }
                } catch (e) {}
                return conn;
            };
        });
        send({ t: 'HttpURLConnection hooked' });
    } catch (e) {
        send({ t: 'HttpURLConnection_not_found', err: e.toString() });
    }

    /* ============ 3. URLConnection.setRequestProperty (抓 cookie) ============ */
    try {
        var URLConnection = Java.use('java.net.URLConnection');
        var srp = URLConnection.setRequestProperty.overload('java.lang.String', 'java.lang.String');
        srp.implementation = function (k, v) {
            if (k.toLowerCase().indexOf('cookie') !== -1 || k.toLowerCase().indexOf('token') !== -1) {
                sendEvent({ t: 'setRequestProperty', key: k, value: v, url: this.getURL ? this.getURL().toString() : '?' });
            }
            return srp.call(this, k, v);
        };
    } catch (e) {
        send({ t: 'setRequestProperty_fail', err: e.toString() });
    }

    /* ============ 4. superlogin prefs ============ */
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
                        if (v) sendEvent({ t: 'superlogin_get', key: keys[i], value: v });
                    } catch (e) {}
                }
                return sp;
            }
            return gpi.call(this, n, m);
        };
    } catch (e) {
        send({ t: 'hook_fail', what: 'superlogin', err: e.toString() });
    }
});