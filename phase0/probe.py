"""Phase 0 read-only probe: connect to OSC 10024, echo heartbeats, send the
/show query (doc: safe to replay), log every message for N seconds."""
import json, socket, struct, sys, time

host, secs, out = sys.argv[1], float(sys.argv[2]), sys.argv[3]

def pad(n): return (4 - n % 4) % 4
def s_enc(s):
    b = s.encode() + b"\0"; return b + b"\0" * pad(len(b))
def s_dec(d, i):
    e = d.index(b"\0", i); s = d[i:e].decode("utf-8", "replace"); i = e + 1
    return s, i + pad(i)
def frame(addr):
    body = s_enc(addr) + s_enc(",")
    return struct.pack("<I", len(body)) + body
def decode(d):
    a, i = s_dec(d, 0)
    if i >= len(d): return a, "", []
    tags, i = s_dec(d, i); args = []
    for t in tags.lstrip(","):
        if t in "if": args.append(struct.unpack_from(">" + t, d, i)[0]); i += 4
        elif t == "s": v, i = s_dec(d, i); args.append(v)
        elif t == "b":
            n = struct.unpack_from(">i", d, i)[0]; i += 4
            args.append({"blob_len": n, "hex": d[i:i+n][:64].hex()}); i += n + pad(n)
        elif t in "TF": args.append(t == "T")
        else: args.append(f"<{t}>"); break
    return a, tags, args

sock = socket.create_connection((host, 10024), timeout=5); sock.settimeout(0.5)
sock.sendall(frame("/show"))
buf, n_hb, msgs, last_hb, t0 = b"", 0, [], time.time(), time.time()
while time.time() - t0 < secs:
    if time.time() - last_hb > 2: sock.sendall(struct.pack("<I", 0)); last_hb = time.time()
    try:
        chunk = sock.recv(65536)
        if not chunk: print("CLOSED by peer at %.1fs" % (time.time() - t0)); break
        buf += chunk
    except socket.timeout: pass
    while len(buf) >= 4:
        n = struct.unpack_from("<I", buf)[0]
        if len(buf) < 4 + n: break
        body, buf = buf[4:4+n], buf[4+n:]
        if n == 0: n_hb += 1; sock.sendall(struct.pack("<I", 0)); continue
        try: a, tags, args = decode(body)
        except Exception as e: a, tags, args = "<undecodable>", "", [repr(e), body[:64].hex()]
        msgs.append({"t": round(time.time() - t0, 2), "addr": a, "tags": tags, "args": args})
sock.close()
with open(out, "w") as f:
    for m in msgs: f.write(json.dumps(m) + "\n")
print(f"messages={len(msgs)} heartbeats_rx={n_hb} duration={time.time()-t0:.1f}s")
