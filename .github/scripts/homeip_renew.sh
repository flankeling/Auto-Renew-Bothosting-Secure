#!/usr/bin/env bash
# 家宽 OpenVPN 整机隧道 + 续期（移植自 Auto-Renew-Bothosting）
set -uo pipefail
curl -fsSL "$HOMEIP_URL" -o /tmp/homeip.yaml
python3 -c "import yaml,json,re;doc=yaml.safe_load(open('/tmp/homeip.yaml'));nodes=[n for n in (doc.get('proxies') or []) if isinstance(n,dict) and n.get('type')=='openvpn'];out=[{'name':n.get('name',''),'ip':n.get('server',''),'port':n.get('port',80),'proto':n.get('proto','tcp')} for n in nodes];score=lambda n: float((re.match(r'([0-9]+(?:\.[0-9]+)?)%',str(n['name'])) or [0,0])[1]);out.sort(key=lambda n:(0 if str(n['proto']).lower()=='tcp' else 1,-score(n)));json.dump(out,open('/tmp/nodes.json','w'));print('nodes:',len(out))"
NODE_COUNT=$(python3 -c "import json;print(len(json.load(open('/tmp/nodes.json'))))")
echo "候选节点数: $NODE_COUNT"
ORIG_IP=$(curl -s -m 10 https://api.ipify.org || echo unknown)
echo "原始出口 IP: ${ORIG_IP%.*}.x"
sudo cp /etc/resolv.conf /tmp/resolv.conf.bak || true
curl -fsSL "$OVPN_URL" -o /tmp/template.ovpn
printf '%s\n%s\n' "$OVPN_USER" "$OVPN_PASS" > /tmp/auth.txt
chmod 600 /tmp/auth.txt
MAX_TRIES=8
if [ "$NODE_COUNT" -lt "$MAX_TRIES" ]; then MAX_TRIES=$NODE_COUNT; fi
renew_done=0
for i in $(seq 0 $((MAX_TRIES-1))); do
NODE_NAME=$(python3 -c "import json;n=json.load(open('/tmp/nodes.json'))[$i];print(n.get('name',''))")
NODE_IP=$(python3 -c "import json;n=json.load(open('/tmp/nodes.json'))[$i];print(n.get('ip',''))")
NODE_PORT=$(python3 -c "import json;n=json.load(open('/tmp/nodes.json'))[$i];print(n.get('port',80))")
NODE_PROTO=$(python3 -c "import json;n=json.load(open('/tmp/nodes.json'))[$i];print(n.get('proto','tcp'))")
echo "===== 尝试节点 $((i+1))/$MAX_TRIES: $NODE_NAME $NODE_PROTO ${NODE_IP%.*}.x:$NODE_PORT ====="
if [ "$NODE_PROTO" != "udp" ]; then
if ! timeout 5 bash -c "cat < /dev/null > /dev/tcp/$NODE_IP/$NODE_PORT" 2>/dev/null; then
echo "预检不通，跳过"
continue
fi
echo "预检通过"
fi
sed -e "s/^remote .*/remote $NODE_IP $NODE_PORT/" -e "s/^proto .*/proto $NODE_PROTO/" -e "s/^auth-user-pass.*/auth-user-pass \/tmp\/auth.txt/" /tmp/template.ovpn > /tmp/client.ovpn
grep -q "^auth-user-pass" /tmp/client.ovpn || echo "auth-user-pass /tmp/auth.txt" >> /tmp/client.ovpn
sudo openvpn --config /tmp/client.ovpn --daemon --log /tmp/openvpn.log --writepid /tmp/openvpn.pid
ok=0
for t in $(seq 1 20); do
if sudo grep -q "Initialization Sequence Completed" /tmp/openvpn.log 2>/dev/null; then ok=1; break; fi
if sudo grep -qi "AUTH_FAILED" /tmp/openvpn.log 2>/dev/null; then break; fi
sleep 2
done
if [ "$ok" != "1" ]; then
echo "节点 $NODE_NAME 隧道未建立，日志尾部:"
sudo tail -n 20 /tmp/openvpn.log || true
sudo pkill openvpn || true
sleep 3
sudo cp /tmp/resolv.conf.bak /etc/resolv.conf || true
continue
fi
NEW_IP=$(curl -s -m 10 https://api.ipify.org || echo unknown)
echo "隧道出口 IP: ${NEW_IP%.*}.x (原始 ${ORIG_IP%.*}.x)"
if [ "$NEW_IP" = "$ORIG_IP" ] || [ "$NEW_IP" = "unknown" ]; then
echo "出口 IP 未变化，判定隧道无效，换节点"
sudo pkill openvpn || true
sleep 3
sudo cp /tmp/resolv.conf.bak /etc/resolv.conf || true
continue
fi
echo "✅ 已走家宽出口，开始续期"
set +e
xvfb-run --auto-servernum python3 app.py 2>&1 | tee /tmp/app.log
rc=${PIPESTATUS[0]}
set -e
if grep -q "Turnstile 验证未通过" /tmp/app.log; then rc=42; fi
if grep -q "登录失败" /tmp/app.log; then rc=42; fi
if grep -qE "error=disconnect|未到达账单页|续期未完成|账单页跳转失败" /tmp/app.log; then rc=42; fi
if [ "$rc" = "0" ]; then
echo "✅ 续期流程完成"
renew_done=1
break
elif [ "$rc" = "42" ]; then
echo "⚠️ 本节点验证未通过，换下一个节点"
sudo pkill openvpn || true
sleep 3
sudo cp /tmp/resolv.conf.bak /etc/resolv.conf || true
continue
else
echo "app.py 退出码 $rc，非验证类失败，不再换节点"
break
fi
done
if [ "$renew_done" != "1" ]; then
echo "所有尝试节点均未完成续期"
exit 1
fi
