"""Adds up the orders of the person who is signed in, and prints the bill as JSON.

A step of truvd-plans/examples/shell/scripts.yaml runs it. The values of the plan and of the
environment come as variables, such as $API_URL and $token. So nothing secret is in the command.
"""
import collections
import json
import os
import sys
import urllib.request

country = sys.argv[1]  # what "params" of the step has

request = urllib.request.Request(os.environ["API_URL"] + "/orders", headers={"Authorization": "Bearer " + os.environ["token"]})
with urllib.request.urlopen(request) as answer:
    orders = [order for order in json.load(answer)["items"] if order["country"] == country]

print(f"Found {len(orders)} orders", file=sys.stderr)  # Truvd shows this as "error", apart from the output
if not orders:
    sys.exit(2)  # any other number than 0 means that something is wrong

cups = collections.Counter()
for order in orders:
    for item in order["items"]:
        cups[item["product"]] += item["count"]
print(json.dumps({"orders": len(orders), "total": sum(order["total"] for order in orders), "bought": cups}))
