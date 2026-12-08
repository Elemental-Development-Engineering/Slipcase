---
title: Quick Start
description: Install Slipcase, claim the first account, and connect your household’s phones and optional AI agents.
---

Bring up Slipcase on a Linux or macOS host with Docker Compose, then claim it from your browser.

## 1. Install

Follow the [install guide](../synced/install/) to choose the published installer or an offline bundle. The installer starts Slipcase and prints a one-time setup link.

## 2. Claim your instance

Open the setup link and create the first admin account. If you need the code again while setup is pending, run `docker compose logs slipcase` from the install directory. [Setup link instructions](../synced/install/#open-the-setup-link)

## 3. Connect phones and agents

Use Tailscale Serve or an HTTPS reverse proxy, then open that HTTPS address on each phone. Sign in and allow camera access to scan a barcode. [HTTPS setup for phones](../synced/deployment/#4-https-on-phones)

For an optional AI agent, enable MCP in Settings and create a `catalog:read` token under **Settings → Agents**. Use the generated configuration in the agent and store the token in its secret store or a private file. [Agent Guide (REST & MCP)](../synced/agent-guide/)
