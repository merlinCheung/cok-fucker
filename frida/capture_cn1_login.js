'use strict';
/*
 * cn1(官方微博渠道)登录帧抓取 —— 只抓**请求方向**的 SFS 明文帧。
 *
 * 复用 capture_plain.js 的 XOR 引擎签名(设备版 0x9e02b8):
 *   void xor_at(char* buf, int len, std::string* key, int offset)
 * 首字节 0x12(SFS_OBJECT) -> 请求, onEnter 即明文。
 *
 * 目标: 看清官方 cn1 包登录帧里 pfId / platformToken / pf / zn 等字段的**真实值**,
 *       以便在 PC 侧复刻(纯凭据登录, 不需要手机在线)。
 *
 * 用法:
 *   python3 frida/frida_capture.py --pkg com.hcg.cok.cn1 \
 *       --script frida/capture_cn1_login.js --seconds 120 --out /tmp/cn1login.jsonl
 */
const OFF = { XOR: 0x9e02b8 };
const MAX = 262144;

function emit(o) { try { send(o); } catch (e) {} }

function hexOf(buf) {
  const u8 = new Uint8Array(buf);
  let s = '';
  for (let i = 0; i < u8.length; i++) s += ('0' + u8[i].toString(16)).slice(-2);
  return s;
}

Process.attachModuleObserver({
  onAdded(module) {
    if (module.name !== 'libgame.so') return;
    const addr = module.base.add(OFF.XOR);
    Interceptor.attach(addr, {
      onEnter(args) {
        this.buf = args[0];
        this.len = args[1].toInt32();
        if (this.len <= 0 || this.len > MAX) { this.skip = true; return; }
        try {
          const b = this.buf.readByteArray(this.len);
          const head = new Uint8Array(b)[0];
          // 0x12 = SFS_OBJECT => 请求方向, onEnter 时缓冲区还是明文
          if (head !== 0x12) { this.skip = true; return; }
          this.hex = hexOf(b);
          this.skip = false;
        } catch (e) { this.skip = true; }
      },
      onLeave() {
        if (this.skip) return;
        emit({ t: 'req', len: this.len, hex: this.hex });
      }
    });
    emit({ t: 'hooked', module: module.name, addr: addr.toString() });
  }
});
