# News Subscriptions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish the approved official feeds without exposing untranslated new English posts or changing existing subscriptions.

**Architecture:** Extend the existing blog and YouTube account configuration. Scope preview-only collection and Chinese publication checks by configured account; filter before public dedup, pagination and archival search. Reuse existing translation cache and public feed adapters; do not modify news/push gates, source schedules, credentials or the production database.

**Tech Stack:** Python, pytest, existing RSS/Atom adapters, Node test runner.

---

- [ ] **Roster / scope:** Add nine blog accounts and four YouTube IDs to `rebang/contract/bloggers.json`; preserve every old account including all attributes. X is excluded: no owner/check/post match in 103 received packages; upstream X sender must add the account first. Do not change the X parser or sender.
- [ ] **Collection / translation:** In `rebang/bloggers/feed.py`, filter Daring Fireball to publisher-hosted editorial paths (`/YYYY/MM/…`, not external links or podcasts) and use actual feed description only for Prusa. In `rebang/bloggers/run.py`, retry transient ToodayLab feed failures once. In `rebang/bloggers/subscriptions.py`, normalize the scoped preview to title/200-character summary, remove full body/blocks, use existing translator cache, and enqueue Latent Space previews under a low-priority kind in `rebang/translate/__init__.py`. No new full-text jobs and no ToodayLab jobs.
- [ ] **Publication:** In `rebang/site/builder.py`, run the scoped projection after newest-version selection but before dedup and any public archive/search/page output. Leave old posts unchanged. Require usable Chinese for each visible nonempty English field; never publish partial/English-echo translation. Keep original source name and URL. No changes to channels/news/push.
- [ ] **Evidence:** In `tests/test_rebang_new_subscriptions.py`, exercise scoped projection and synthesized RSS/Atom → translator cache → site build with incomplete and complete translations. Assert no incomplete IDs in pages, search/deep links, or archive inputs, exact old roster preservation and old English post behavior. Run focused pytest, full repository Python/Node tests at latest main, and obtain the requested independent Magpie review before merging.
- [ ] **Release sequencing:** Do not operate on production DB, release directory or locks before #152 two-round acceptance. After authorized deployment, verify the live version, each listed source and recent linked content, Chinese display and attribution; attach screenshots. Report unavailable sources separately.
