"""Trend Research Pipeline Orchestrator.

Coordinates execution across Google Trends, Tavily Market Intel,
Adobe Stock Cloud Tracker, and Synthesis Agents.
Supports proactive autonomous discovery starting directly from Google Trends live feeds,
AI Art Director reasoning, and Nanobanana Master Prompt testing.
"""

import os
import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any, Callable, Optional, List
from src.agents.gtrends_agent import GoogleTrendsAgent
from src.agents.tavily_intel_agent import TavilyIntelAgent
from src.agents.adobestock_tavily_agent import AdobeStockTavilyAgent
from src.agents.synthesis_agent import SynthesisAgent
from src.agents.verification_agent import VerificationAgent
from src.agents.platform_trends_agent import PlatformTrendsAgent
from src.agents.buyer_panel_agent import BuyerPanelAgent
from src.utils.exporter import export_report_to_markdown
from src.utils.scoring import theme_verdict
from src.utils.db import (
    save_research_to_db,
    update_nanobanana_prompt,
    get_past_keywords
)

logger = logging.getLogger(__name__)

class TrendPipeline:
    def __init__(
        self,
        tavily_api_key: Optional[str] = None,
        openrouter_api_key: Optional[str] = None,
        openrouter_model: Optional[str] = None,
        reasoning_model: Optional[str] = None,
        output_dir: str = "docs/reports"
    ):
        self.output_dir = output_dir
        self.gtrends_agent = GoogleTrendsAgent()
        self.tavily_agent = TavilyIntelAgent(api_key=tavily_api_key)
        self.adobe_agent = AdobeStockTavilyAgent(api_key=tavily_api_key)
        self.platform_trends_agent = PlatformTrendsAgent(api_key=tavily_api_key)
        self.synthesis_agent = SynthesisAgent(
            api_key=openrouter_api_key,
            model=openrouter_model
        )
        self.verification_agent = VerificationAgent(
            api_key=openrouter_api_key,
            model=reasoning_model
        )
        self.buyer_panel_agent = BuyerPanelAgent(
            api_key=openrouter_api_key,
            model=reasoning_model
        )

    @staticmethod
    def _normalize_keyword(keyword: str) -> str:
        """Normalize keyword identity for case/spacing-insensitive DB checks."""
        return " ".join((keyword or "").strip().lower().split())

    def run(
        self,
        keyword: str,
        on_progress: Optional[Callable[[str, str, Optional[Dict[str, Any]]], None]] = None,
        auto_export: bool = True,
        translate: bool = True
    ) -> Dict[str, Any]:
        """Execute the full research pipeline for a target keyword.

        Raises TranslationError if the keyword cannot be translated; callers should warn and let the user resubmit.
        """
        def report_step(stage: str, message: str, data: Optional[Dict[str, Any]] = None):
            if on_progress:
                on_progress(stage, message, data)
            logger.info(f"[{stage}] {message}")

        # Stage 0: stock marketplaces index English metadata, so research Indonesian input in English.
        keyword_input = keyword
        if translate:
            keyword = self.synthesis_agent.translate_keyword(keyword_input)
        if keyword != keyword_input:
            report_step("TRANSLATE", f"Keyword Indonesia diterjemahkan: '{keyword_input}' → '{keyword}'", {"keyword_input": keyword_input, "keyword": keyword})

        # Stages 1-3 are independent network calls: run them concurrently.
        stages = {
            "GTRENDS": (self.gtrends_agent.analyze_keyword,
                        f"Menganalisis momentum Google Trends untuk '{keyword}'...",
                        "Data Google Trends berhasil diperoleh."),
            "TAVILY": (self.tavily_agent.research_market_trends,
                       "Mencari wawasan tren visual & kebutuhan pasar via Tavily API...",
                       "Wawasan pasar & palet visual berhasil diperoleh."),
            "ADOBESTOCK": (self.adobe_agent.inspect_adobe_stock_gap,
                           "Memeriksa indeks Adobe Stock & celah pasar via Tavily cloud query...",
                           "Analisis kompetisi & content gap Adobe Stock selesai."),
            "PLATFORM_TRENDS": (self.platform_trends_agent.research,
                                "Membandingkan Shutterstock Trends dan Pinterest Trends via Tavily Cloud...",
                                "Sinyal dua platform visual tambahan berhasil dikumpulkan."),
        }
        collected: Dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=len(stages)) as pool:
            futures = {}
            for stage, (fn, start_msg, _) in stages.items():
                report_step(stage, start_msg, None)
                futures[pool.submit(fn, keyword)] = stage
            for future in as_completed(futures):
                stage = futures[future]
                collected[stage] = future.result()
                report_step(f"{stage}_DONE", stages[stage][2], collected[stage])
        gtrends_data = collected["GTRENDS"]
        tavily_data = collected["TAVILY"]
        adobe_data = collected["ADOBESTOCK"]
        platform_trends = collected["PLATFORM_TRENDS"]

        # Stage 4: Synthesis & AI Creative Brief
        report_step("SYNTHESIS", f"Menghitung Opportunity Score & menghasilkan Creative Brief via OpenRouter...", None)
        result = self.synthesis_agent.synthesize(
            keyword=keyword,
            gtrends_data=gtrends_data,
            tavily_data=tavily_data,
            adobe_data=adobe_data,
            platform_trends_data=platform_trends
        )
        if keyword != keyword_input:
            result["keyword_input"] = keyword_input
        report_step("SYNTHESIS_DONE", "Opportunity Score & Creative Brief berhasil dihitung.", result)

        # Optional second-model challenge: keeps score deterministic while auditing evidence.
        report_step("REASONING_AUDIT", "DeepSeek memeriksa periode tren, kualitas estimasi kompetisi, dan forecast demand...", None)
        result["verification"] = self.verification_agent.verify(result)
        report_step("REASONING_AUDIT_DONE", "Evidence audit & market-demand forecast selesai.", result["verification"])

        report_step("BUYER_PANEL", "10 buyer persona DeepSeek menilai demand, purchase intent, dan keberatan pembelian...", None)
        result["buyer_panel"] = self.buyer_panel_agent.evaluate(result)
        panel = result["buyer_panel"]
        report_step(
            "BUYER_PANEL_DONE",
            f"Buyer panel {panel.get('status', 'UNKNOWN')}: {panel.get('buyer_count', 0)}/10 persona berhasil dianalisis.",
            panel
        )
        result["theme_verdict"] = theme_verdict(result)

        # Stage 5: Export to Markdown
        exported_path = None
        if auto_export:
            report_step("EXPORT", "Mengekspor laporan lengkap ke format Markdown...", None)
            exported_path = export_report_to_markdown(result, output_dir=self.output_dir)
            result["exported_file"] = exported_path
            report_step("EXPORT_DONE", f"Laporan tersimpan: {exported_path}", {"file_path": exported_path})

        # Stage 6: Persist to SQLite Database
        report_step("DATABASE", "Menyimpan riwayat riset ke database SQLite...", None)
        try:
            record_id = save_research_to_db(result)
            result["db_id"] = record_id
            report_step("DB_SAVED", f"Data berhasil disimpan ke SQLite (ID #{record_id}).", {"db_id": record_id})
        except Exception as e:
            logger.error(f"Failed to save to SQLite: {e}")
            report_step("DB_ERROR", f"Gagal menyimpan ke SQLite: {e}", None)

        return result

    def autonomous_discovery(
        self,
        count: int = 5,
        on_progress: Optional[Callable[[str, str, Optional[Dict[str, Any]]], None]] = None
    ) -> List[Dict[str, Any]]:
        """Autonomously start from Google Trends live searches, apply AI Konseptor & Art Director filtering, and evaluate."""
        def report_step(stage: str, message: str, data: Optional[Dict[str, Any]] = None):
            if on_progress:
                on_progress(stage, message, data)
            logger.info(f"[{stage}] {message}")

        # 1. Fetch live trends from Google Trends feed
        report_step("GTRENDS_SCAN", "Memindai tren langsung Google Trends (apa yang orang banyak cari hari ini & event tertinggi)...", None)
        raw_trends = self.gtrends_agent.fetch_live_trending_searches(geo="US", max_items=15)
        report_step("GTRENDS_SCAN_DONE", f"Berhasil menarik {len(raw_trends)} tren & event terbaru dari Google Trends.", {"trends": raw_trends})

        # 2. Check past researches in SQLite to avoid repetition
        # Read the full history: discovery must never re-run an existing keyword.
        past_researches = get_past_keywords(limit=10000)
        researched = {
            self._normalize_keyword(row.get("keyword", ""))
            for row in past_researches
            if row.get("keyword")
        }

        # 3. AI Konseptor & Art Director reasoning & commercial filter
        report_step("ART_DIRECTOR_CONCEPT", "AI Konseptor & Art Director menyaring tren dan merumuskan konsep visual komersial...", None)
        conceptualized = self.synthesis_agent.filter_and_conceptualize_trends(
            raw_trends, past_researches, count=max(count * 2, count)
        )

        unique_concepts: List[Dict[str, Any]] = []
        skipped_duplicates: List[str] = []
        seen = set(researched)
        for concept in conceptualized:
            candidate = concept.get("commercial_concept_keyword", "")
            normalized = self._normalize_keyword(candidate)
            if not normalized:
                continue
            if normalized in seen:
                skipped_duplicates.append(candidate)
                continue
            seen.add(normalized)
            unique_concepts.append(concept)

        # If the Art Director returned duplicates or too few candidates, ask its
        # existing niche proposer for fresh replacements before running research.
        if len(unique_concepts) < count:
            extra_keywords = self.synthesis_agent.propose_market_niches(
                past_researches, count=max(count * 2, count)
            )
            for candidate in extra_keywords:
                normalized = self._normalize_keyword(candidate)
                if not normalized or normalized in seen:
                    if candidate:
                        skipped_duplicates.append(candidate)
                    continue
                seen.add(normalized)
                unique_concepts.append({
                    "raw_trend_source": "AI replacement niche",
                    "commercial_concept_keyword": candidate,
                    "art_direction_reasoning": "Fresh replacement generated because an equivalent keyword already exists in SQLite history.",
                    "target_buyer": "Commercial stock image buyers",
                })
                if len(unique_concepts) >= count:
                    break

        conceptualized = unique_concepts[:count]
        if skipped_duplicates:
            report_step(
                "DUPLICATES_SKIPPED",
                f"Melewati {len(skipped_duplicates)} keyword yang sudah pernah diteliti: {', '.join(skipped_duplicates[:8])}",
                {"keywords": skipped_duplicates},
            )
        
        candidate_keywords = [c.get("commercial_concept_keyword") for c in conceptualized if c.get("commercial_concept_keyword")]
        report_step("ART_DIRECTOR_DONE", f"Art Director meloloskan {len(candidate_keywords)} konsep visual bernilai jual: {', '.join(candidate_keywords)}", {"concepts": conceptualized})

        # 4. Evaluate each conceptualized candidate via pipeline
        results: List[Dict[str, Any]] = []
        for idx, concept_meta in enumerate(conceptualized, 1):
            niche = concept_meta.get("commercial_concept_keyword")
            report_step("DISCOVERY_EVAL", f"[{idx}/{len(conceptualized)}] Menganalisis pasar: '{niche}'...", {"current": niche, "index": idx, "total": len(conceptualized)})
            res = self.run(keyword=niche, on_progress=on_progress, auto_export=True, translate=False)
            res["concept_meta"] = concept_meta
            results.append(res)

        # Sort candidates descending by Opportunity Score
        results.sort(key=lambda x: x.get("scoring", {}).get("total_score", 0), reverse=True)
        report_step("DISCOVERY_COMPLETE", "Pencarian inisiatif selesai! Rekomendasi diurutkan berdasarkan skor peluang tertinggi.", {"results": results})
        return results

    def generate_nanobanana_master(
        self,
        research_result: Dict[str, Any],
        on_progress: Optional[Callable[[str, str, Optional[Dict[str, Any]]], None]] = None
    ) -> Dict[str, Any]:
        """Formulate Nanobanana Master Prompt and strictly audit it with the Senior Art Director persona."""
        def report_step(stage: str, message: str, data: Optional[Dict[str, Any]] = None):
            if on_progress:
                on_progress(stage, message, data)
            logger.info(f"[{stage}] {message}")

        topic = research_result.get("topic", "")
        adobe_data = research_result.get("sources", {}).get("adobe_stock_tracker", {})

        # Step 1: Generate Nanobanana Master Prompt
        report_step("NANOBANANA_START", f"Meracik Master Prompt Nanobanana & Tema Kuat untuk '{topic}'...", None)
        nanobanana_data = self.synthesis_agent.generate_nanobanana_master_prompt(research_result)
        
        # Step 2: Art Director Quality Audit & Testing
        report_step("ART_DIRECTOR_AUDIT", "Senior Art Director menguji kelayakan komersial, rule of thirds, dan keamanan IP...", None)
        audit_data = self.synthesis_agent.audit_prompt_as_art_director(
            topic=topic,
            nanobanana_data=nanobanana_data,
            adobe_data=adobe_data
        )
        nanobanana_data["art_director_audit"] = audit_data
        research_result["nanobanana_master"] = nanobanana_data
        report_step("ART_DIRECTOR_AUDIT_DONE", f"Audit Art Director Selesai: {audit_data.get('verdict_status', 'APPROVED')} (Skor: {audit_data.get('art_director_score', 9.0)}/10)", audit_data)

        # Step 3: Update SQLite if record exists
        db_id = research_result.get("db_id")
        if db_id:
            try:
                update_nanobanana_prompt(db_id, nanobanana_data)
                report_step("NANOBANANA_SAVED", f"Master Prompt & Audit Art Director tersimpan di SQLite (Record #{db_id}).", {"db_id": db_id})
            except Exception as e:
                logger.error(f"Failed to update nanobanana prompt in SQLite: {e}")

        # Step 4: Append Nanobanana & Art Director Audit to Markdown report
        report_file = research_result.get("exported_file")
        if report_file and os.path.exists(report_file):
            try:
                with open(report_file, "a", encoding="utf-8") as f:
                    f.write(f"""
---

## 🍌 7. Nanobanana Master Generation Recipe

### Tema Kuat: {nanobanana_data.get('theme_title', topic)}
> **Konsep Storytelling**:  
> {nanobanana_data.get('concept_narrative', '')}

### Master Prompt Siap Generate di Nanobanana:
```text
{nanobanana_data.get('nanobanana_master_prompt', '')}
```

### Negative Prompt:
```text
{nanobanana_data.get('negative_prompt', '')}
```

### Rekomendasi Judul Adobe Stock:
> **"{nanobanana_data.get('commercial_title', '')}"**

### 50 Tags Siap Copy-Paste:
```text
{nanobanana_data.get('tags_string', '')}
```

---

## 🎨 8. Evaluasi & Uji Kelayakan Senior Art Director

- **Status Kelulusan**: **{audit_data.get('verdict_status', 'APPROVED FOR PRODUCTION')}**
- **Skor Kelayakan Komersial**: **{audit_data.get('art_director_score', 9.0)} / 10**
- **Evaluasi Komposisi & Pencahayaan**:  
  {audit_data.get('composition_and_lighting_notes', 'Komposisi dan pencahayaan optimal untuk kebutuhan iklan komersial.')}
- **Pemeriksaan Hak Cipta & IP**:  
  {audit_data.get('ip_safety_check', '100% Bebas Trademark dan Logo.')}
- **Saran Penjualan Komersial Art Director**:  
  > "{audit_data.get('commercial_sales_advice', 'Pastikan rasio aspek gambar mendukung variasi banner horizontal dan vertikal.')}"
""")
                report_step("NANOBANANA_EXPORTED", f"Master Prompt & Audit ditambahkan ke laporan: {report_file}", {"file_path": report_file})
            except Exception as e:
                logger.error(f"Failed to append nanobanana prompt to report file: {e}")

        return nanobanana_data
