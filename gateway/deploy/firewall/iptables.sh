#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# iptables equivalent of nftables.conf, using ipset for provider addresses.
# Run as root. Keep the ipsets current from DNS (see nftables.conf).
set -eu

GATEWAY_USER="${GATEWAY_USER:-undenia-gateway}"

ipset -exist create undenia-providers4 hash:ip family inet timeout 3600
ipset -exist create undenia-providers6 hash:ip family inet6 timeout 3600

for host in api.openai.com api.anthropic.com api.mistral.ai; do
  for ip in $(getent ahostsv4 "$host" | awk '{print $1}' | sort -u); do
    ipset -exist add undenia-providers4 "$ip"
  done
  for ip in $(getent ahostsv6 "$host" | awk '{print $1}' | sort -u); do
    ipset -exist add undenia-providers6 "$ip"
  done
done

iptables -N UNDENIA_EGRESS 2>/dev/null || iptables -F UNDENIA_EGRESS
iptables -A UNDENIA_EGRESS -m owner --uid-owner "$GATEWAY_USER" -j RETURN
iptables -A UNDENIA_EGRESS -p tcp --dport 443 -m set --match-set undenia-providers4 dst -j LOG --log-prefix "undenia-bypass "
iptables -A UNDENIA_EGRESS -p tcp --dport 443 -m set --match-set undenia-providers4 dst -j REJECT --reject-with tcp-reset
iptables -C OUTPUT -j UNDENIA_EGRESS 2>/dev/null || iptables -I OUTPUT -j UNDENIA_EGRESS

ip6tables -N UNDENIA_EGRESS 2>/dev/null || ip6tables -F UNDENIA_EGRESS
ip6tables -A UNDENIA_EGRESS -m owner --uid-owner "$GATEWAY_USER" -j RETURN
ip6tables -A UNDENIA_EGRESS -p tcp --dport 443 -m set --match-set undenia-providers6 dst -j LOG --log-prefix "undenia-bypass "
ip6tables -A UNDENIA_EGRESS -p tcp --dport 443 -m set --match-set undenia-providers6 dst -j REJECT --reject-with tcp-reset
ip6tables -C OUTPUT -j UNDENIA_EGRESS 2>/dev/null || ip6tables -I OUTPUT -j UNDENIA_EGRESS
