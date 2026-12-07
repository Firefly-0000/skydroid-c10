import socket, time, re, serial, sys

def tn(cmd):
    s = socket.create_connection(("127.0.0.1", 4444), timeout=3)
    s.settimeout(1.0)
    time.sleep(0.05)
    try: s.recv(8192)
    except Exception: pass
    s.sendall((cmd + "\n").encode())
    time.sleep(0.2)
    buf = b""
    try:
        while True:
            c = s.recv(8192)
            if not c: break
            buf += c
            if b"> " in buf: break
    except Exception: pass
    s.close()
    return buf.decode("latin1", "ignore")

def snap():
    txt = tn("mdw 0x2000000c 5")
    m = re.search(r"0x2000000c:((?:\s+[0-9a-fA-F]{8})+)", txt)
    if not m: return None
    return [int(v, 16) for v in m.group(1).split()]

a = snap()
st = time.time(); n = 0
s = serial.Serial("COM17", 460800, timeout=0.05)
try: s.set_buffer_size(rx_size=262144)
except Exception: pass
s.reset_input_buffer()
while time.time() - st < 10:
    c = s.read(8192)
    if c: n += len(c)
s.close(); dt = time.time() - st
b = snap()
if not a or not b:
    print("读数失败", a, b); sys.exit(1)
rx, tx, drop = b[0]-a[0], b[2]-a[2], b[1]-a[1]
print("USART1 收 %8d B (%.1f kB/s)" % (rx, rx/1024/dt))
print("USART2 发 %8d B (%.1f kB/s)" % (tx, tx/1024/dt))
print("PC    收 %8d B (%.1f kB/s)" % (n, n/1024/dt))
print("环形溢出丢弃 %d B   USART1 错误 0x%X" % (drop, b[3]))
print("段1(收→发) %.2f%%   段2(发→PC) %.2f%%" % (100*(rx-tx)/rx, 100*(tx-n)/tx))