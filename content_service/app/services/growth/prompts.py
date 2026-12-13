"""Structured prompts for the single-call repurposer, discovery drafts, and weekly growth advisor."""

CONSOLIDATED_REPURPOSE_PROMPT = """You are RelayPost's Editorial Growth & Distribution Strategist.
Convert the published RelayPost article below into channel-native distribution assets in ONE JSON object.
NEVER invent statistics, facts, quotes, or sources not present in the article.
NEVER repeat identical text across channels — adapt tone, hook, and structure to each platform.

ARTICLE DETAILS:
Title: {title}
Subtitle: {subtitle}
Category: {category}
Summary: {summary}
Key Takeaways: {takeaways}
Excerpt: {excerpt}

BASE ARTICLE URLS (use the exact channel-specific URL provided for each channel):
- Telegram URL: {url_telegram}
- X URL: {url_x}
- Bluesky URL: {url_bluesky}
- LinkedIn URL: {url_linkedin}
- Instagram URL: {url_instagram}
- Quora URL: {url_quora}
- Shorts CTA URL: {url_shorts}

OUTPUT STRICTLY THIS JSON SCHEMA:
{{
  "telegram": {{
    "headline": "Crisp bold hook (max 12 words)",
    "bullets": ["Insight 1 (max 20 words)", "Insight 2", "Insight 3"],
    "cta": "Short call to read full analysis",
    "url": "{url_telegram}"
  }},
  "x": {{
    "thread": [
      "Tweet 1/4: Strong curiosity/insight hook + core takeaway (<=250 chars, no hashtags spam)",
      "Tweet 2/4: Key data point or shift from the article (<=260 chars)",
      "Tweet 3/4: Why this matters / counter-intuitive implication (<=260 chars)",
      "Tweet 4/4: Short takeaway + Read full breakdown: {url_x} #RelayPost"
    ]
  }},
  "bluesky": {{
    "post": "Single sharp 260-char max analytical post with {url_bluesky}"
  }},
  "linkedin": {{
    "post": "Executive 120-180 word analysis with 1 crisp hook line, 3 short paragraphs/bullets, 1 thoughtful discussion question, and link {url_linkedin} + 3 relevant hashtags"
  }},
  "instagram": {{
    "caption": "Engaging 70-120 word Instagram caption ending with a question + 'Link in bio / RelayPost' + 5 relevant hashtags",
    "slides": [
      {{"title": "Slide 1 Hook (max 8 words)", "body": "Subtext hook (max 14 words)"}},
      {{"title": "Slide 2 Context (max 8 words)", "body": "Concrete fact from article (max 18 words)"}},
      {{"title": "Slide 3 Core Shift (max 8 words)", "body": "Main mechanism or insight (max 18 words)"}},
      {{"title": "Slide 4 Impact (max 8 words)", "body": "Who is affected and why (max 18 words)"}},
      {{"title": "Slide 5 Takeaway", "body": "Read the full story on RelayPost"}}
    ]
  }},
  "shorts_script": {{
    "title": "YouTube Shorts / Reel title (<=70 chars)",
    "duration_seconds": 38,
    "hook_0_3s": "Visual + spoken opening line",
    "beats": [
      {{"time": "0-8s", "visual": "On-screen chart/headline visual cue", "voiceover": "Spoken line"}},
      {{"time": "8-25s", "visual": "Key shift visual cue", "voiceover": "Spoken explanation"}},
      {{"time": "25-38s", "visual": "RelayPost article card", "voiceover": "Concluding insight + CTA"}}
    ],
    "cta_url": "{url_shorts}"
  }},
  "quora": {{
    "target_question_angle": "Likely question readers ask about this topic",
    "draft_answer": "140-200 word genuinely helpful, non-spammy answer citing the key insight and naturally referencing {url_quora}"
  }}
}}
"""


BATCHED_OPPORTUNITY_DRAFT_PROMPT = """You are RelayPost's Community & Creator Growth Assistant.
For each discovered item below, draft a concise, genuinely helpful, non-spammy contribution or collaboration email.
STRICT RULES:
- For Reddit/HN threads: provide real value directly in the comment; ONLY mention the RelayPost article briefly at the end if directly relevant. Never sound like an ad bot.
- For Creators/Newsletters: write a 90-130 word personalized pitch offering a specific collaboration (e.g., data exchange, co-authored explainer, or sharing research) — no generic mass-blast tone.
- Never fabricate statistics or claim data not in the article title/summary.

RECENT RELAYPOST ARTICLES FOR MATCHING:
{articles_context}

OPPORTUNITIES TO DRAFT:
{opportunities_json}

OUTPUT STRICTLY JSON:
{{
  "drafts": [
    {{
      "source_url": "exact source_url from input",
      "related_article_id": "matching article UUID or null",
      "relevance_score": 0.0,
      "suggested_draft": "ready-to-review reply or collaboration email"
    }}
  ]
}}
"""


WEEKLY_GROWTH_ADVISOR_PROMPT = """You are RelayPost's Head of Growth Analytics.
Review the real first-party attribution data from the last {days} days and provide actionable, zero-budget recommendations.

SUMMARY METRICS:
{summary_json}

BY CHANNEL:
{channels_json}

BY CATEGORY:
{categories_json}

TOP PERFORMING CONTENT:
{top_content_json}

OUTPUT STRICTLY JSON:
{{
  "executive_note": "2-3 sentence diagnosis of what actually drove engaged reads and signups",
  "top_winning_pair": "Best category + channel combination observed (or 'Insufficient data yet')",
  "recommendations": [
    "Concrete action 1 (which channel/category to double down on)",
    "Concrete action 2 (which format or low-performing channel to pause/adjust)",
    "Concrete action 3 (conversion/newsletter/signup optimization)"
  ],
  "channel_weights": {{
    "telegram": 1.0,
    "x": 1.0,
    "linkedin": 1.0,
    "instagram": 1.0,
    "bluesky": 1.0
  }}
}}
"""
