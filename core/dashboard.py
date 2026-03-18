"""
TARB Dashboard Server
=====================
aiohttp web server that serves a real-time dark-theme dashboard
and pushes live bot state via WebSocket.

GRIDPHANTOMDEV aesthetic: dark backgrounds, neon cyan/green accents,
monospace terminal feel, glowing elements, live-updating panels.

Usage (standalone test):
    python -m core.dashboard

Integrated: called by tarb_bot.py via DashboardServer.start()
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone, timedelta
from typing import Set

from aiohttp import web

logger = logging.getLogger("tarb.dashboard")

# Eastern Time (UTC-5, no DST handling — good enough for display)
ET = timezone(timedelta(hours=-5))

def et_now() -> str:
    """Current time formatted as HH:MM:SS in Eastern."""
    return datetime.now(ET).strftime("%H:%M:%S")


# ─── Dashboard HTML ──────────────────────────────────────────────────────────────

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>GRIDPHANTOMDEV · Temporal Arbitrage Dashboard</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@300;400;500;600;700&family=Outfit:wght@300;400;600;700&display=swap');

  :root {
    --bg-primary: #080600;
    --bg-secondary: #0d0a00;
    --bg-card: #100d04;
    --bg-card-hover: #1a1405;
    --border: #2a1f00;
    --border-glow: #ff8c0022;
    --cyan: #ff8c00;
    --cyan-dim: #ff8c0088;
    --cyan-glow: #ff8c0033;
    --green: #00ff88;
    --green-dim: #00ff8888;
    --green-glow: #00ff8833;
    --red: #ff2222;
    --red-dim: #ff222288;
    --red-glow: #ff222233;
    --yellow: #ffaa00;
    --yellow-dim: #ffaa0088;
    --purple: #e8820c;
    --text-primary: #e2e8f0;
    --text-secondary: #94a3b8;
    --text-dim: #64748b;
    --mono: 'JetBrains Mono', monospace;
    --sans: 'Outfit', sans-serif;
  }

  * { margin: 0; padding: 0; box-sizing: border-box; }

  body {
    background: var(--bg-primary);
    color: var(--text-primary);
    font-family: var(--mono);
    font-size: 13px;
    min-height: 100vh;
    overflow-x: hidden;
  }

  /* ── Scanline overlay ── */
  body::after {
    content: '';
    position: fixed;
    inset: 0;
    background: repeating-linear-gradient(
      0deg,
      transparent,
      transparent 2px,
      rgba(255, 140, 0, 0.012) 2px,
      rgba(255, 140, 0, 0.012) 4px
    );
    pointer-events: none;
    z-index: 9999;
  }

  /* ── Header ── */
  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 16px 24px;
    border-bottom: 1px solid var(--border);
    background: var(--bg-secondary);
    position: sticky;
    top: 0;
    z-index: 100;
  }

  .header-left {
    display: flex;
    align-items: center;
    gap: 16px;
  }

  .logo {
    font-family: var(--sans);
    font-weight: 700;
    font-size: 20px;
    letter-spacing: 3px;
    text-transform: uppercase;
    background: linear-gradient(135deg, #ff8c00, #00ff88);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    text-shadow: 0 0 30px var(--cyan-glow);
  }

  .logo-sub {
    font-size: 10px;
    color: var(--text-dim);
    letter-spacing: 2px;
    text-transform: uppercase;
  }

  .header-brand {
    display: flex;
    align-items: center;
    gap: 12px;
  }

  .brand-logo {
    width: 44px;
    height: 44px;
    object-fit: contain;
    filter: drop-shadow(0 0 8px #ff8c0088);
    border-radius: 4px;
  }

  /* ── Drawdown Tier Badge ── */
  .drawdown-badge {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 5px 12px;
    border-radius: 20px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1px;
    text-transform: uppercase;
    font-family: var(--mono);
  }

  .dd-tier-label {
    font-size: 9px;
    opacity: 0.6;
    font-weight: 400;
    letter-spacing: 2px;
  }

  .dd-green {
    background: var(--green-glow);
    border: 1px solid var(--green-dim);
    color: var(--green);
  }
  .dd-yellow {
    background: rgba(255,214,0,0.1);
    border: 1px solid rgba(255,214,0,0.5);
    color: var(--yellow);
  }
  .dd-orange {
    background: rgba(255,140,0,0.12);
    border: 1px solid rgba(255,140,0,0.5);
    color: #ff8c00;
  }
  .dd-red {
    background: var(--red-glow);
    border: 1px solid var(--red-dim);
    color: var(--red);
    animation: pulse-red 1.5s ease-in-out infinite;
  }

  @keyframes pulse-red {
    0%, 100% { box-shadow: 0 0 4px var(--red-dim); }
    50% { box-shadow: 0 0 14px var(--red-dim); }
  }

  .status-badge {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 14px;
    border-radius: 20px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 1px;
    text-transform: uppercase;
  }

  .status-badge.live {
    background: var(--green-glow);
    border: 1px solid var(--green-dim);
    color: var(--green);
  }

  .status-badge.dry {
    background: #ff8c0022;
    border: 1px solid #ff8c0088;
    color: #ff8c00;
  }

  .status-badge.offline {
    background: #ff222222;
    border: 1px solid #ff222288;
    color: #ff2222;
  }

  .pulse {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: currentColor;
    animation: pulse 2s ease-in-out infinite;
  }

  @keyframes pulse {
    0%, 100% { opacity: 1; box-shadow: 0 0 4px currentColor; }
    50% { opacity: 0.4; box-shadow: 0 0 12px currentColor; }
  }

  .header-right {
    display: flex;
    align-items: center;
    gap: 20px;
    font-size: 11px;
    color: var(--text-secondary);
  }

  .header-right .val { color: #ff8c00; font-weight: 600; }

  /* ── Grid Layout ── */
  .dashboard {
    display: grid;
    grid-template-columns: 1fr 1fr 1fr 1fr;
    grid-template-rows: auto auto 1fr;
    gap: 12px;
    padding: 16px 24px;
    max-width: 1800px;
    margin: 0 auto;
  }

  /* ── Stat Cards Row ── */
  .stat-cards {
    grid-column: 1 / -1;
    display: grid;
    grid-template-columns: repeat(6, 1fr);
    gap: 12px;
  }

  .stat-card {
    background: var(--bg-card);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 16px;
    position: relative;
    overflow: hidden;
    transition: border-color 0.3s;
  }

  .stat-card:hover {
    border-color: var(--cyan-dim);
  }

  .stat-card::before {
    content: '';
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 2px;
    background: linear-gradient(90deg, transparent, #ff8c00, transparent);
    opacity: 0.5;
  }

  .stat-label {
    font-size: 10px;
    color: var(--text-dim);
    letter-spacing: 2px;
    text-transform: uppercase;
    margin-bottom: 8px;
  }

  .stat-value {
    font-size: 22px;
    font-weight: 700;
    font-family: var(--sans);
  }

  .stat-value.positive { color: var(--green); }
  .stat-value.negative { color: #ff2222; }
  .stat-value.neutral { color: #ff8c00; }

  .stat-sub {
    font-size: 10px;
    color: var(--text-dim);
    margin-top: 4px;
  }

  /* ── Panel ── */
  .panel {
    background: var(--bg-card);
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
    display: flex;
    flex-direction: column;
  }

  .panel-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 12px 16px;
    border-bottom: 1px solid var(--border);
    background: var(--bg-secondary);
  }

  .panel-title {
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 2px;
    text-transform: uppercase;
    color: var(--text-secondary);
  }

  .panel-badge {
    font-size: 10px;
    padding: 2px 8px;
    border-radius: 10px;
    background: #ff8c0022;
    color: #ff8c00;
    border: 1px solid #ff8c0066;
  }

  .panel-body {
    padding: 12px 16px;
    flex: 1;
    overflow-y: auto;
  }

  /* ── Price Tickers ── */
  .price-row {
    grid-column: 1 / -1;
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 12px;
  }

  .ticker {
    background: var(--bg-card);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 16px;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .ticker-left {
    display: flex;
    align-items: center;
    gap: 12px;
  }

  .ticker-icon {
    width: 36px;
    height: 36px;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 700;
    font-size: 13px;
    font-family: var(--sans);
    overflow: hidden;
    padding: 2px;
  }

  .ticker-icon.btc { background: #ff8c0022; border: 1px solid #ff8c0044; }
  .ticker-icon.eth { background: #627eea22; border: 1px solid #627eea44; }
  .ticker-icon.sol { background: #9945ff22; border: 1px solid #9945ff44; }

  .ticker-icon img {
    width: 100%;
    height: 100%;
    object-fit: contain;
    border-radius: 50%;
  }

  .ticker-name { font-weight: 600; font-size: 14px; }
  .ticker-source { font-size: 10px; color: var(--text-dim); }

  .ticker-price {
    font-size: 20px;
    font-weight: 700;
    font-family: var(--sans);
    text-align: right;
  }

  .ticker-move {
    font-size: 11px;
    text-align: right;
    margin-top: 2px;
  }

  .ticker-move.up { color: var(--green); }
  .ticker-move.down { color: var(--red); }
  .ticker-move.flat { color: var(--text-dim); }

  .ticker-regime {
    font-size: 9px;
    font-weight: 600;
    letter-spacing: 1px;
    text-transform: uppercase;
    padding: 1px 6px;
    border-radius: 3px;
    margin-top: 3px;
    display: inline-block;
  }
  .ticker-regime.trending { color: var(--green); background: var(--green-glow); border: 1px solid var(--green-dim); }
  .ticker-regime.choppy { color: #ff2222; background: #ff222222; border: 1px solid #ff222266; }
  .ticker-regime.unknown { color: #664400; background: #1a1000; border: 1px solid #2a1f00; }

  /* ── Positions Table ── */
  .positions { grid-column: 1 / 3; }
  .right-stack { grid-column: 3 / 5; display: flex; flex-direction: column; gap: 12px; }

  table {
    width: 100%;
    border-collapse: collapse;
  }

  th {
    font-size: 10px;
    color: var(--text-dim);
    letter-spacing: 1px;
    text-transform: uppercase;
    padding: 8px 10px;
    text-align: left;
    border-bottom: 1px solid var(--border);
    position: sticky;
    top: 0;
    background: var(--bg-card);
  }

  td {
    padding: 8px 10px;
    font-size: 12px;
    border-bottom: 1px solid #1e293b44;
    white-space: nowrap;
  }

  tr:hover td {
    background: var(--bg-card-hover);
  }

  .side-up {
    color: var(--green);
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 4px;
    background: var(--green-glow);
  }

  .side-down {
    color: #ff2222;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 4px;
    background: #ff222222;
  }

  .conviction-bar {
    width: 50px;
    height: 6px;
    background: var(--border);
    border-radius: 3px;
    overflow: hidden;
    display: inline-block;
    vertical-align: middle;
    margin-left: 6px;
  }

  .conviction-fill {
    height: 100%;
    border-radius: 3px;
    background: linear-gradient(90deg, #ff8c00, #00ff88);
    transition: width 0.5s;
  }

  /* ── Event Log ── */
  .log-panel { max-height: 180px; }
  .signals { /* inside right-stack */ }

  .log-entry {
    padding: 4px 0;
    font-size: 11px;
    color: var(--text-secondary);
    border-bottom: 1px solid #1e293b22;
    display: flex;
    gap: 12px;
  }

  .log-ts {
    color: var(--text-dim);
    min-width: 80px;
    flex-shrink: 0;
  }

  .log-type {
    min-width: 70px;
    flex-shrink: 0;
    font-weight: 600;
    text-transform: uppercase;
    font-size: 10px;
    letter-spacing: 1px;
  }

  .log-type.signal { color: #ffd600; }
  .log-type.entry  { color: var(--green); }
  .log-type.exit   { color: #4fc3f7; }
  .log-type.info   { color: #64748b; }
  .log-type.error  { color: #ff2222; }
  /* legacy aliases kept for safety */
  .log-type.trade  { color: var(--green); }
  .log-type.win    { color: #4fc3f7; }
  .log-type.loss   { color: #4fc3f7; }
  .log-type.regime { color: #64748b; }

  .log-msg { flex: 1; }

  /* ── P&L Breakdown ── */
  .breakdown { grid-column: 1 / 3; }
  .risk { grid-column: 3 / 5; }

  .breakdown-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 8px 0;
    border-bottom: 1px solid #1e293b44;
  }

  .breakdown-label {
    color: var(--text-secondary);
    font-size: 12px;
  }

  .breakdown-val {
    font-weight: 600;
    font-size: 13px;
  }

  /* ── Risk Gauge ── */
  .risk-bar-container {
    padding: 8px 0;
    border-bottom: 1px solid #1e293b44;
  }

  .risk-bar-label {
    display: flex;
    justify-content: space-between;
    margin-bottom: 6px;
    font-size: 11px;
    color: var(--text-secondary);
  }

  .risk-bar {
    width: 100%;
    height: 8px;
    background: var(--border);
    border-radius: 4px;
    overflow: hidden;
  }

  .risk-bar-fill {
    height: 100%;
    border-radius: 4px;
    transition: width 0.5s, background 0.3s;
  }

  .risk-bar-fill.safe { background: var(--green); }
  .risk-bar-fill.warning { background: #ff8c00; }
  .risk-bar-fill.danger { background: #ff2222; }

  /* ── Connection indicator ── */
  .ws-status {
    position: fixed;
    bottom: 12px;
    right: 16px;
    font-size: 10px;
    color: var(--text-dim);
    display: flex;
    align-items: center;
    gap: 6px;
    z-index: 100;
  }

  .ws-dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
  }

  .ws-dot.connected { background: var(--green); box-shadow: 0 0 6px var(--green); }
  .ws-dot.disconnected { background: #ff2222; box-shadow: 0 0 6px #ff2222; }

  /* ── Animations ── */
  @keyframes fadeInUp {
    from { opacity: 0; transform: translateY(8px); }
    to { opacity: 1; transform: translateY(0); }
  }

  .fade-in {
    animation: fadeInUp 0.3s ease-out;
  }

  @keyframes flash-green {
    0%, 100% { background: transparent; }
    50% { background: var(--green-glow); }
  }

  @keyframes flash-red {
    0%, 100% { background: transparent; }
    50% { background: #ff222233; }
  }

  .flash-win { animation: flash-green 0.6s ease-out; }
  .flash-loss { animation: flash-red 0.6s ease-out; }

  /* ── Empty State ── */
  .empty-state {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: 28px 16px;
    gap: 6px;
  }

  .empty-state .es-main {
    font-size: 13px;
    color: var(--text-secondary);
    letter-spacing: 1px;
  }

  .empty-state .es-sub {
    font-size: 11px;
    color: var(--text-dim);
    letter-spacing: 1px;
  }

  .empty-state .es-expiry {
    font-size: 11px;
    color: #ff8c00;
    letter-spacing: 1px;
    margin-top: 2px;
  }

  /* ── Scrollbar ── */
  ::-webkit-scrollbar { width: 4px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: var(--border); border-radius: 2px; }
  ::-webkit-scrollbar-thumb:hover { background: #ff8c0066; }

  /* ── Responsive ── */
  @media (max-width: 1200px) {
    .stat-cards { grid-template-columns: repeat(3, 1fr); }
    .dashboard { grid-template-columns: 1fr 1fr; }
    .positions, .right-stack, .breakdown, .risk { grid-column: 1 / -1; }
  }
</style>
</head>
<body>

<!-- HEADER -->
<div class="header">
  <div class="header-left">
    <div class="header-brand">
      <img class="brand-logo" src="data:image/png;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/4gHYSUNDX1BST0ZJTEUAAQEAAAHIAAAAAAQwAABtbnRyUkdCIFhZWiAH4AABAAEAAAAAAABhY3NwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAA9tYAAQAAAADTLQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAlkZXNjAAAA8AAAACRyWFlaAAABFAAAABRnWFlaAAABKAAAABRiWFlaAAABPAAAABR3dHB0AAABUAAAABRyVFJDAAABZAAAAChnVFJDAAABZAAAAChiVFJDAAABZAAAAChjcHJ0AAABjAAAADxtbHVjAAAAAAAAAAEAAAAMZW5VUwAAAAgAAAAcAHMAUgBHAEJYWVogAAAAAAAAb6IAADj1AAADkFhZWiAAAAAAAABimQAAt4UAABjaWFlaIAAAAAAAACSgAAAPhAAAts9YWVogAAAAAAAA9tYAAQAAAADTLXBhcmEAAAAAAAQAAAACZmYAAPKnAAANWQAAE9AAAApbAAAAAAAAAABtbHVjAAAAAAAAAAEAAAAMZW5VUwAAACAAAAAcAEcAbwBvAGcAbABlACAASQBuAGMALgAgADIAMAAxADb/2wBDAAUDBAQEAwUEBAQFBQUGBwwIBwcHBw8LCwkMEQ8SEhEPERETFhwXExQaFRERGCEYGh0dHx8fExciJCIeJBweHx7/2wBDAQUFBQcGBw4ICA4eFBEUHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh7/wAARCAQABAADASIAAhEBAxEB/8QAHQABAAAHAQEAAAAAAAAAAAAAAAECAwUGBwgECf/EAEoQAAIBAwIDBAYIBAQEBAYDAQABAgMEBQYRByExEkFRYQgTIjJxgRQjQlKRobHBFWJy0RYkM4JDU5LhJTREohdUY3Oy8BijwtL/xAAbAQEAAwADAQAAAAAAAAAAAAAAAQUGAgMEB//EADsRAQABAwEEBgsAAAYCAgMAAAABAgMEBREhMUEGElFhcYETFCIykaGxwdHh8CNCUmJy8RUzJESCorL/2gAMAwEAAhEDEQA/AOMgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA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AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAD//2Q==" alt="GRIDPHANTOMDEV">
      <div>
        <div class="logo">GRIDPHANTOMDEV</div>
        <div class="logo-sub">Temporal Arbitrage Engine</div>
      </div>
    </div>
    <div id="statusBadge" class="status-badge dry">
      <div class="pulse"></div>
      <span id="statusText">DRY RUN</span>
    </div>
    <div id="drawdownBadge" class="drawdown-badge dd-green">
      <span class="dd-tier-label">M3</span>
      <span id="drawdownTier">GREEN</span>
    </div>
  </div>
  <div class="header-right">
    <span>UPTIME <span class="val" id="uptime">00:00:00</span></span>
    <span>BANKROLL <span class="val" id="bankroll">$0.00</span></span>
    <span id="clockDisplay"></span>
  </div>
</div>

<!-- DASHBOARD GRID -->
<div class="dashboard">

  <!-- PRICE TICKERS -->
  <div class="price-row">
    <div class="ticker" id="ticker-btc">
      <div class="ticker-left">
        <div class="ticker-icon btc"><img src="https://assets.coingecko.com/coins/images/1/small/bitcoin.png" alt="BTC" onerror="this.parentElement.innerHTML='₿'"></div>
        <div>
          <div class="ticker-name">BTC/USD</div>
          <div class="ticker-source">Chainlink RTDS</div>
        </div>
      </div>
      <div>
        <div class="ticker-price" id="price-btc">—</div>
        <div class="ticker-move flat" id="move-btc">—</div>
        <div class="ticker-regime unknown" id="regime-btc">—</div>
      </div>
    </div>
    <div class="ticker" id="ticker-eth">
      <div class="ticker-left">
        <div class="ticker-icon eth"><img src="https://assets.coingecko.com/coins/images/279/small/ethereum.png" alt="ETH" onerror="this.parentElement.innerHTML='Ξ'"></div>
        <div>
          <div class="ticker-name">ETH/USD</div>
          <div class="ticker-source">Chainlink RTDS</div>
        </div>
      </div>
      <div>
        <div class="ticker-price" id="price-eth">—</div>
        <div class="ticker-move flat" id="move-eth">—</div>
        <div class="ticker-regime unknown" id="regime-eth">—</div>
      </div>
    </div>
    <div class="ticker" id="ticker-sol">
      <div class="ticker-left">
        <div class="ticker-icon sol"><img src="https://assets.coingecko.com/coins/images/4128/small/solana.png" alt="SOL" onerror="this.parentElement.innerHTML='◎'"></div>
        <div>
          <div class="ticker-name">SOL/USD</div>
          <div class="ticker-source">Chainlink RTDS</div>
        </div>
      </div>
      <div>
        <div class="ticker-price" id="price-sol">—</div>
        <div class="ticker-move flat" id="move-sol">—</div>
        <div class="ticker-regime unknown" id="regime-sol">—</div>
      </div>
    </div>
  </div>

  <!-- STAT CARDS -->
  <div class="stat-cards">
    <div class="stat-card">
      <div class="stat-label">Net P&L</div>
      <div class="stat-value neutral" id="statPnl">$0.00</div>
      <div class="stat-sub" id="statRoi">0.0% ROI</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Win Rate</div>
      <div class="stat-value neutral" id="statWinRate">—</div>
      <div class="stat-sub" id="statWL">0W / 0L</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Trades Today</div>
      <div class="stat-value neutral" id="statTrades">0</div>
      <div class="stat-sub" id="statWagered">$0.00 wagered</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Fees Paid</div>
      <div class="stat-value neutral" id="statFees">$0.00</div>
      <div class="stat-sub" id="statFeeRate">0.0% avg</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Best Trade</div>
      <div class="stat-value positive" id="statBest">—</div>
      <div class="stat-sub">today</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Worst Trade</div>
      <div class="stat-value negative" id="statWorst">—</div>
      <div class="stat-sub">today</div>
    </div>
  </div>

  <!-- OPEN POSITIONS -->
  <div class="panel positions">
    <div class="panel-header">
      <span class="panel-title">Open Positions</span>
      <span class="panel-badge" id="posCount">0</span>
    </div>
    <div class="panel-body">
      <table>
        <thead>
          <tr>
            <th>Side</th>
            <th>Market</th>
            <th>Entry</th>
            <th>Cost</th>
            <th>Conv.</th>
            <th>Age</th>
          </tr>
        </thead>
        <tbody id="positionsBody">
          <tr><td colspan="6" id="posEmptyState"><div class="empty-state"><span class="es-main">Waiting for signal...</span><span class="es-sub">Monitoring markets</span></div></td></tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- RIGHT STACK: Log on top, Signals below -->
  <div class="right-stack">

    <!-- EVENT LOG -->
    <div class="panel log-panel">
      <div class="panel-header">
        <span class="panel-title">Event Log</span>
        <span class="panel-badge" id="logCount">0</span>
      </div>
      <div class="panel-body" id="logBody" style="overflow-y:auto;max-height:160px">
      </div>
    </div>

    <!-- RECENT SIGNALS -->
    <div class="panel signals">
      <div class="panel-header">
        <span class="panel-title">Recent Signals</span>
        <span class="panel-badge" id="sigCount">0</span>
      </div>
      <div class="panel-body">
        <table>
          <thead>
            <tr>
              <th>Time</th>
              <th>Side</th>
              <th>Market</th>
              <th>Move</th>
              <th>Lag</th>
              <th>Conv.</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody id="signalsBody">
            <tr><td colspan="7" style="color:var(--text-dim);text-align:center;padding:24px">Awaiting signals...</td></tr>
          </tbody>
        </table>
      </div>
    </div>

  </div>

  <!-- P&L BREAKDOWN -->
  <div class="panel breakdown">
    <div class="panel-header">
      <span class="panel-title">P&L Breakdown</span>
    </div>
    <div class="panel-body" id="breakdownBody">
      <div class="breakdown-row">
        <span class="breakdown-label">Loading...</span>
        <span class="breakdown-val">—</span>
      </div>
    </div>
  </div>

  <!-- RISK STATUS -->
  <div class="panel risk">
    <div class="panel-header">
      <span class="panel-title">Risk Status</span>
    </div>
    <div class="panel-body" id="riskBody">
      <div class="risk-bar-container">
        <div class="risk-bar-label">
          <span>Daily Loss</span>
          <span id="riskLossVal">$0 / $50</span>
        </div>
        <div class="risk-bar">
          <div class="risk-bar-fill safe" id="riskLossBar" style="width:0%"></div>
        </div>
      </div>
      <div class="risk-bar-container">
        <div class="risk-bar-label">
          <span>Trade Count</span>
          <span id="riskTradeVal">0 / 100</span>
        </div>
        <div class="risk-bar">
          <div class="risk-bar-fill safe" id="riskTradeBar" style="width:0%"></div>
        </div>
      </div>
      <div class="risk-bar-container">
        <div class="risk-bar-label">
          <span>Open Positions</span>
          <span id="riskPosVal">0 / 3</span>
        </div>
        <div class="risk-bar">
          <div class="risk-bar-fill safe" id="riskPosBar" style="width:0%"></div>
        </div>
      </div>
      <div class="risk-bar-container" style="margin-top:6px">
        <div class="risk-bar-label" style="margin-bottom:8px">
          <span style="font-weight:600;color:var(--text-primary)">Drawdown Guard (M3)</span>
          <span id="ddHwmLabel" style="color:var(--text-secondary)">HWM: $—</span>
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px">
          <div style="flex:1">
            <div class="risk-bar">
              <div class="risk-bar-fill safe" id="ddDrawBar" style="width:0%"></div>
            </div>
          </div>
          <span id="ddPctLabel" style="font-size:11px;color:var(--text-secondary);min-width:60px;text-align:right">0.0% from HWM</span>
        </div>
        <div style="display:flex;justify-content:space-between;margin-top:8px;font-size:10px;color:var(--text-dim);letter-spacing:1px">
          <span>YELLOW @15%</span>
          <span>ORANGE @25%</span>
          <span>RED @40%</span>
        </div>
      </div>
    </div>
  </div>



</div>

<!-- WS Status -->
<div class="ws-status">
  <div class="ws-dot disconnected" id="wsDot"></div>
  <span id="wsLabel">Connecting...</span>
</div>

<script>
// ─── State ──────────────────────────────────────────────────────
let ws = null;
let startTime = Date.now();
let signals = [];
const MAX_LOG = 200;
const MAX_SIGNALS = 5;
let logEntries = [];

function parseVal(v) {
  if (v === null || v === undefined) return 0;
  return parseFloat(String(v).replace(/[$,]/g, '')) || 0;
}

// ─── WebSocket ──────────────────────────────────────────────────
let reconnectAttempts = 0;
const MAX_RECONNECT_DELAY = 10000;

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws`);

  ws.onopen = () => {
    document.getElementById('wsDot').className = 'ws-dot connected';
    document.getElementById('wsLabel').textContent = 'Live';
    reconnectAttempts = 0;
  };

  ws.onclose = () => {
    document.getElementById('wsDot').className = 'ws-dot disconnected';
    reconnectAttempts++;
    const delay = Math.min(1000 * Math.pow(1.5, reconnectAttempts), MAX_RECONNECT_DELAY);
    document.getElementById('wsLabel').textContent = `Reconnecting (${Math.round(delay/1000)}s)...`;
    setTimeout(connectWS, delay);
  };

  ws.onerror = () => {
    try { ws.close(); } catch(e) {}
  };

  ws.onmessage = (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      handleMessage(msg);
    } catch(e) {}
  };
}

// ─── Message Handler ────────────────────────────────────────────
function handleMessage(msg) {
  switch(msg.type) {
    case 'state': updateFullState(msg.data); break;
    case 'price': updatePrice(msg.data); break;
    case 'signal': addSignal(msg.data); break;
    case 'log': addLog(msg.data); break;
    case 'trade': addLog({ type: 'entry', ...msg.data }); break;
    case 'resolve': addLog({ type: 'exit', ...msg.data }); break;
    case 'regime': updateRegime(msg.data); break;
    case 'drawdown': updateDrawdown(msg.data); break;
  }
}

// ─── Full State Update ──────────────────────────────────────────
function updateFullState(s) {
  if (!s) return;
  const t = s.today || {};

  // Mode
  const badge = document.getElementById('statusBadge');
  const statusText = document.getElementById('statusText');
  if (s.mode === 'LIVE') {
    badge.className = 'status-badge live';
    statusText.textContent = 'LIVE';
  } else {
    badge.className = 'status-badge dry';
    statusText.textContent = 'DRY RUN';
  }

  if (s.bankroll) document.getElementById('bankroll').textContent = '$' + parseVal(s.bankroll).toFixed(2);

  // Stats
  const pnl = parseVal(t.net_pnl);
  const pnlEl = document.getElementById('statPnl');
  pnlEl.textContent = (pnl >= 0 ? '+' : '') + '$' + pnl.toFixed(2);
  pnlEl.className = 'stat-value ' + (pnl > 0 ? 'positive' : pnl < 0 ? 'negative' : 'neutral');

  document.getElementById('statRoi').textContent = (t.roi || '0.0%') + (String(t.roi||'').includes('%') ? '' : '%') + ' ROI';

  const wr = t.win_rate || '—';
  document.getElementById('statWinRate').textContent = wr;
  document.getElementById('statWL').textContent = `${t.wins||0}W / ${t.losses||0}L`;

  document.getElementById('statTrades').textContent = t.trades || 0;
  document.getElementById('statWagered').textContent = (t.total_wagered || '$0.00') + ' wagered';

  document.getElementById('statFees').textContent = t.total_fees || '$0.0000';
  const wagered = parseVal(t.total_wagered);
  const fees = parseVal(t.total_fees);
  document.getElementById('statFeeRate').textContent = wagered > 0 ? (fees/wagered*100).toFixed(1) + '% avg' : '0.0% avg';

  document.getElementById('statBest').textContent = t.best || '—';
  document.getElementById('statWorst').textContent = t.worst || '—';

  // Positions
  const positions = s.positions || [];
  document.getElementById('posCount').textContent = positions.length;
  const tbody = document.getElementById('positionsBody');
  if (positions.length === 0) {
    tbody.innerHTML = '<tr><td colspan="6" id="posEmptyState"><div class="empty-state"><span class="es-main">Waiting for signal...</span><span class="es-sub">Monitoring markets</span></div></td></tr>';
  } else {
    tbody.innerHTML = positions.map(p => `
      <tr class="fade-in">
        <td><span class="side-${p.side.toLowerCase()}">${p.side}</span></td>
        <td>${formatSlug(p.market)}</td>
        <td>${p.entry.toFixed(2)}</td>
        <td>${p.cost}</td>
        <td>
          ${p.conviction}
          <div class="conviction-bar"><div class="conviction-fill" style="width:${parseFloat(p.conviction)*100}%"></div></div>
        </td>
        <td>${p.age}</td>
      </tr>
    `).join('');
  }

  // P&L Breakdown
  const bBody = document.getElementById('breakdownBody');
  let bHtml = '';
  if (t.pnl_by_asset) {
    for (const [k,v] of Object.entries(t.pnl_by_asset)) {
      const val = parseVal(v);
      bHtml += `<div class="breakdown-row">
        <span class="breakdown-label">${k.toUpperCase()}</span>
        <span class="breakdown-val" style="color:${val>=0?'var(--green)':'var(--red)'}">${v}</span>
      </div>`;
    }
  }
  if (t.pnl_by_timeframe) {
    for (const [k,v] of Object.entries(t.pnl_by_timeframe)) {
      const val = parseVal(v);
      bHtml += `<div class="breakdown-row">
        <span class="breakdown-label">${k}</span>
        <span class="breakdown-val" style="color:${val>=0?'var(--green)':'var(--red)'}">${v}</span>
      </div>`;
    }
  }
  bBody.innerHTML = bHtml || '<div class="breakdown-row"><span class="breakdown-label">No data yet</span><span class="breakdown-val">—</span></div>';

  // Risk bars
  const lossLimit = parseVal(s.daily_loss_limit) || 50;
  const tradeLimit = parseInt(s.daily_trade_limit) || 100;
  const posLimit = parseInt(s.max_concurrent) || 3;
  const curLoss = Math.abs(Math.min(0, pnl));
  const curTrades = parseInt(t.trades || 0);
  const curPos = positions.length;

  updateRiskBar('riskLoss', curLoss, lossLimit, `$${curLoss.toFixed(0)} / $${lossLimit}`);
  updateRiskBar('riskTrade', curTrades, tradeLimit, `${curTrades} / ${tradeLimit}`);
  updateRiskBar('riskPos', curPos, posLimit, `${curPos} / ${posLimit}`);
}

function updateRiskBar(prefix, value, max, label) {
  const pct = Math.min(100, (value / max) * 100);
  document.getElementById(prefix + 'Val').textContent = label;
  const bar = document.getElementById(prefix + 'Bar');
  bar.style.width = pct + '%';
  bar.className = 'risk-bar-fill ' + (pct < 50 ? 'safe' : pct < 80 ? 'warning' : 'danger');
}

// ─── Price Updates ──────────────────────────────────────────────
function updatePrice(d) {
  if (!d || !d.symbol) return;
  const sym = d.symbol.toLowerCase();
  const priceEl = document.getElementById('price-' + sym);
  const moveEl = document.getElementById('move-' + sym);
  if (!priceEl) return;

  priceEl.textContent = '$' + formatNum(d.price);

  if (d.move_bps !== undefined && d.move_bps !== null) {
    const bps = d.move_bps;
    moveEl.textContent = (bps >= 0 ? '+' : '') + bps.toFixed(1) + ' bps';
    moveEl.className = 'ticker-move ' + (bps > 0 ? 'up' : bps < 0 ? 'down' : 'flat');
  }
}

// ─── Regime ─────────────────────────────────────────────────────
function updateRegime(d) {
  if (!d || !d.asset) return;
  const sym = d.asset.toLowerCase();
  const el = document.getElementById('regime-' + sym);
  if (!el) return;
  const state = (d.state || 'unknown').toLowerCase();
  el.textContent = state;
  el.className = 'ticker-regime ' + state;
}

// ─── Drawdown Guard ─────────────────────────────────────────────
function updateDrawdown(d) {
  if (!d) return;
  const tier = (d.tier || 'GREEN').toUpperCase();
  const badge = document.getElementById('drawdownBadge');
  const tierEl = document.getElementById('drawdownTier');
  const hwmLabel = document.getElementById('ddHwmLabel');
  const pctLabel = document.getElementById('ddPctLabel');
  const bar = document.getElementById('ddDrawBar');

  tierEl.textContent = tier;
  const classMap = { GREEN:'dd-green', YELLOW:'dd-yellow', ORANGE:'dd-orange', RED:'dd-red' };
  badge.className = 'drawdown-badge ' + (classMap[tier] || 'dd-green');

  if (d.hwm !== undefined) hwmLabel.textContent = 'HWM: $' + parseFloat(d.hwm).toFixed(2);
  const pct = d.drawdown_pct !== undefined ? parseFloat(d.drawdown_pct) : 0;
  pctLabel.textContent = pct.toFixed(1) + '% from HWM';

  // Color the bar by tier
  const barPct = Math.min(100, (pct / 40) * 100);
  bar.style.width = barPct + '%';
  const barClass = tier === 'GREEN' ? 'safe' : tier === 'YELLOW' ? 'warning' : 'danger';
  bar.className = 'risk-bar-fill ' + barClass;

  // Threshold tick marks baked into the container labels above
}

// ─── Signals ────────────────────────────────────────────────────
function addSignal(d) {
  signals.unshift(d);
  if (signals.length > MAX_SIGNALS) signals.pop();
  document.getElementById('sigCount').textContent = signals.length;

  const tbody = document.getElementById('signalsBody');
  tbody.innerHTML = signals.map(s => `
    <tr class="fade-in">
      <td>${s.time || '—'}</td>
      <td><span class="side-${(s.direction||'').toLowerCase()}">${s.direction}</span></td>
      <td>${formatSlug(s.market||'')}</td>
      <td>${s.move_bps ? (s.move_bps > 0 ? '+' : '') + s.move_bps.toFixed(1) : '—'}</td>
      <td>${s.odds_lag ? s.odds_lag.toFixed(3) : '—'}</td>
      <td>
        ${s.conviction ? s.conviction.toFixed(2) : '—'}
        ${s.conviction ? `<div class="conviction-bar"><div class="conviction-fill" style="width:${s.conviction*100}%"></div></div>` : ''}
      </td>
      <td>${s.result || '—'}</td>
    </tr>
  `).join('');
}

// ─── Log ────────────────────────────────────────────────────────
function addLog(d) {
  logEntries.unshift(d);
  if (logEntries.length > MAX_LOG) logEntries.pop();
  document.getElementById('logCount').textContent = logEntries.length;

  const body = document.getElementById('logBody');
  const entry = document.createElement('div');
  entry.className = 'log-entry fade-in';
  const type = d.type || 'info';
  entry.innerHTML = `
    <span class="log-ts">${d.time || new Date().toLocaleTimeString('en-US', { timeZone: 'America/New_York' })}</span>
    <span class="log-type ${type}">${type.toUpperCase()}</span>
    <span class="log-msg">${d.message || d.msg || JSON.stringify(d)}</span>
  `;
  body.prepend(entry);
  if (body.children.length > MAX_LOG) body.lastChild.remove();
}

// ─── Helpers ────────────────────────────────────────────────────
function formatSlug(slug) {
  return slug.replace(/^(btc|eth|sol)-updown-/, (_, a) => a.toUpperCase() + ' ').replace(/-/g, ' ');
}

function formatNum(n) {
  const v = parseVal(n);
  if (v >= 1000) return v.toLocaleString(undefined, {minimumFractionDigits:2, maximumFractionDigits:2});
  return v.toFixed(2);
}

// ─── Clock & Uptime (Eastern Time) ──────────────────────────────
setInterval(() => {
  const now = new Date();
  const et = new Date(now.toLocaleString('en-US', { timeZone: 'America/New_York' }));
  document.getElementById('clockDisplay').textContent = et.toLocaleTimeString('en-US', { timeZone: 'America/New_York' }) + ' ET';

  const elapsed = Math.floor((Date.now() - startTime) / 1000);
  const h = String(Math.floor(elapsed/3600)).padStart(2,'0');
  const m = String(Math.floor((elapsed%3600)/60)).padStart(2,'0');
  const s = String(elapsed%60).padStart(2,'0');
  document.getElementById('uptime').textContent = `${h}:${m}:${s}`;
}, 1000);

// ─── Init ───────────────────────────────────────────────────────
connectWS();
</script>
</body>
</html>
"""


# ─── WebSocket Server ────────────────────────────────────────────────────────────

class DashboardServer:
    """
    aiohttp web server for the TARB dashboard.
    Serves the HTML page at / and pushes live updates via WebSocket at /ws.
    """

    def __init__(self, port: int = 8080):
        self.port = port
        self._app = web.Application()
        self._clients: Set[web.WebSocketResponse] = set()
        self._runner = None

        # State provider functions (set by tarb_bot.py)
        self._get_state = None
        self._get_prices = None
        
        # Trade history provider (set by tarb_bot.py)
        self._get_trade_history = None

        # Event history ring buffer — survives client reconnects
        self._event_history: list = []
        self._max_history = 200

        self._app.router.add_get("/", self._handle_index)
        self._app.router.add_get("/ws", self._handle_ws)
        self._app.router.add_get("/api/state", self._handle_api_state)

    def set_state_provider(self, fn):
        """Register a function that returns the current bot state dict."""
        self._get_state = fn

    def set_price_provider(self, fn):
        """Register a function that returns current prices dict."""
        self._get_prices = fn

    def set_trade_history_provider(self, fn):
        """Register a function that returns list of closed position dicts."""
        self._get_trade_history = fn

    def _record_event(self, event: dict):
        """Store an event in the ring buffer for replay on reconnect."""
        self._event_history.append(event)
        if len(self._event_history) > self._max_history:
            self._event_history = self._event_history[-self._max_history:]

    async def start(self):
        """Start the web server."""
        self._runner = web.AppRunner(self._app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", self.port)
        await site.start()
        logger.info(f"Dashboard running at http://localhost:{self.port}")

    async def stop(self):
        """Stop the web server."""
        for ws in list(self._clients):
            try:
                await ws.close()
            except Exception:
                pass
        self._clients.clear()
        if self._runner:
            try:
                await self._runner.cleanup()
            except Exception as e:
                logger.debug(f"Runner cleanup error (safe to ignore): {e}")
        logger.info("Dashboard stopped")

    # ─── HTTP Handlers ───────────────────────────────────────────

    async def _handle_index(self, request):
        return web.Response(text=DASHBOARD_HTML, content_type="text/html")

    async def _handle_api_state(self, request):
        state = self._get_state() if self._get_state else {}
        return web.json_response(state)

    async def _handle_ws(self, request):
        ws = web.WebSocketResponse(heartbeat=20)  # Server-side ping every 20s
        await ws.prepare(request)
        self._clients.add(ws)
        logger.info(f"Dashboard client connected ({len(self._clients)} total)")

        # Send initial state
        if self._get_state:
            try:
                await ws.send_json({"type": "state", "data": self._get_state()})
            except Exception:
                pass

        # Replay trade history from tracker (closed positions)
        if self._get_trade_history:
            try:
                trades = self._get_trade_history()
                for trade in trades:
                    await ws.send_json(trade)
            except Exception as e:
                logger.debug(f"Trade history replay error: {e}")

        # Replay event history (signals, logs, trades, resolutions)
        for event in self._event_history:
            try:
                await ws.send_json(event)
            except Exception:
                break

        try:
            async for msg in ws:
                # Handle pong or any client messages
                pass
        except Exception as e:
            logger.debug(f"WS handler error: {e}")
        finally:
            self._clients.discard(ws)
            logger.info(f"Dashboard client disconnected ({len(self._clients)} total)")

        return ws

    # ─── Push Methods ────────────────────────────────────────────

    async def broadcast(self, msg: dict):
        """Send a message to all connected dashboard clients."""
        if not self._clients:
            return
        data = json.dumps(msg)
        dead = set()
        for ws in self._clients:
            try:
                await ws.send_str(data)
            except Exception:
                dead.add(ws)
        self._clients -= dead

    async def push_state(self):
        """Push full state update to all clients."""
        if self._get_state:
            await self.broadcast({"type": "state", "data": self._get_state()})

    async def push_price(self, symbol: str, price: float, move_bps: float = None):
        """Push a price update."""
        await self.broadcast({
            "type": "price",
            "data": {"symbol": symbol, "price": price, "move_bps": move_bps}
        })

    async def push_signal(self, signal: dict):
        """Push a signal event."""
        signal["time"] = et_now()
        msg = {"type": "signal", "data": signal}
        self._record_event(msg)
        await self.broadcast(msg)

    async def push_log(self, log_type: str, message: str):
        """Push a log event."""
        msg = {
            "type": "log",
            "data": {
                "type": log_type,
                "message": message,
                "time": et_now(),
            }
        }
        self._record_event(msg)
        await self.broadcast(msg)

    async def push_trade(self, trade_data: dict):
        """Push a trade execution event."""
        trade_data["time"] = et_now()
        msg = {"type": "trade", "data": trade_data}
        self._record_event(msg)
        await self.broadcast(msg)

    async def push_resolve(self, resolve_data: dict):
        """Push a resolution event."""
        resolve_data["time"] = et_now()
        msg = {"type": "resolve", "data": resolve_data}
        self._record_event(msg)
        await self.broadcast(msg)

    async def push_regime(self, asset: str, state: str, dcr: float = None, nr: float = None):
        """Push a regime state update for an asset ticker badge."""
        data = {"asset": asset, "state": state}
        if dcr is not None:
            data["dcr"] = round(dcr, 3)
        if nr is not None:
            data["nr"] = round(nr, 3)
        await self.broadcast({"type": "regime", "data": data})

    # ─── Periodic State Push ─────────────────────────────────────

    async def push_drawdown(self, tier: str, hwm: float = None, bankroll: float = None, drawdown_pct: float = None):
        """Push a drawdown guard state update (M3)."""
        data = {"tier": tier}
        if hwm is not None:
            data["hwm"] = round(hwm, 2)
        if bankroll is not None:
            data["bankroll"] = round(bankroll, 2)
        if drawdown_pct is not None:
            data["drawdown_pct"] = round(drawdown_pct, 2)
        await self.broadcast({"type": "drawdown", "data": data})

    async def run_push_loop(self, interval: float = 3.0):
        """Periodically push full state to all connected clients."""
        while True:
            try:
                await self.push_state()
            except Exception as e:
                logger.debug(f"Dashboard push error: {e}")
            await asyncio.sleep(interval)
