import hashlib
import hmac
import json
import time
import httpx

BASE = "https://tomato-live-backend-fvxy.onrender.com"
WEBHOOK_SECRET = "whsec_aiopen_r2_test"

client = httpx.Client(base_url=BASE, timeout=90.0)

print("1. Health check:", client.get("/health").json())

# 2. Create eval actors
actors = client.post("/api/eval/actors", json={
    "riders": 1,
    "restaurants": 1,
    "customers": 1,
    "near": {"lat": 12.9716, "lng": 77.5946},
    "rider_capacity": 2,
}).json()
rider = actors["riders"][0]
restaurant = actors["restaurants"][0]
customer = actors["customers"][0]
print("2. Actors created OK:", rider["id"], restaurant["id"], customer["id"])

# 3. Create order (with Idempotency-Key)
idem_key = f"idem-{int(time.time())}"
r1 = client.post(
    "/api/orders",
    headers={"Authorization": f"Bearer {customer['token']}", "Idempotency-Key": idem_key},
    json={"restaurant_id": restaurant["id"], "items": [{"name": "Biryani", "qty": 1}], "total": 250.0},
)
order = r1.json()
print("3. Order created:", order["id"], order["status"])

# Test duplicate idempotency key
r2 = client.post(
    "/api/orders",
    headers={"Authorization": f"Bearer {customer['token']}", "Idempotency-Key": idem_key},
    json={"restaurant_id": restaurant["id"], "items": [{"name": "Biryani", "qty": 1}], "total": 250.0},
)
assert r2.json()["id"] == order["id"], "Idempotency failed!"
print("   Idempotency check PASSED")

# 4. Signed payment webhook
event = {
    "id": f"evt_{int(time.time())}",
    "type": "payment.succeeded",
    "data": {"order_id": order["id"], "amount": 250.0},
}
raw = json.dumps(event).encode()
ts = str(int(time.time()))
sig = hmac.new(WEBHOOK_SECRET.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
wh = client.post(
    "/api/payments/webhook",
    content=raw,
    headers={"Content-Type": "application/json", "X-Signature": f"t={ts},v1={sig}"},
)
print("4. Payment webhook:", wh.status_code, wh.json())

# 5. Rider sends location ping
loc = client.post(
    f"/api/riders/{rider['id']}/location",
    headers={"Authorization": f"Bearer {rider['token']}"},
    json={"lat": 12.9720, "lng": 77.5950},
)
print("5. Rider location:", loc.status_code, loc.json())

# 6. Restaurant marks order READY -> triggers async dispatch worker
st = client.post(
    f"/api/orders/{order['id']}/status",
    headers={"Authorization": f"Bearer {restaurant['token']}"},
    json={"status": "READY"},
)
print("6. Order READY:", st.status_code, st.json()["status"])

# Wait for background worker to create offer
time.sleep(3)
offers = client.get(
    f"/api/riders/{rider['id']}/offers",
    headers={"Authorization": f"Bearer {rider['token']}"},
).json()
print("7. Rider offers:", offers)

if offers["offers"]:
    off_id = offers["offers"][0]["offer_id"]
    acc = client.post(
        f"/api/riders/{rider['id']}/offers/{off_id}/accept",
        headers={"Authorization": f"Bearer {rider['token']}"},
    )
    print("8. Offer accepted:", acc.status_code, acc.json())

# 9. Grounded AI support check
sup = client.post(
    "/api/support/ask",
    headers={"Authorization": f"Bearer {customer['token']}"},
    json={"order_id": order["id"], "question": "Where is my order?"},
)
print("9. AI support:", sup.status_code, sup.json())