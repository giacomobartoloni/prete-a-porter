"""
Web scraping module for retrieving liturgical data from Catholic sources.

This module provides scrapers for:
- evangelizo.org: Daily Gospel readings and liturgical information

Error handling includes automatic retries and graceful
degradation to lectionary data when web services are unavailable.
"""

import asyncio
import logging
import os
from datetime import datetime, timedelta
from typing import Optional
import re
import json

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

try:
    import httpx
    HAS_HTTPX = True
except ImportError:
    HAS_HTTPX = False

try:
    from bs4 import BeautifulSoup
    HAS_BS4 = True
except ImportError:
    HAS_BS4 = False


class ScraperError(Exception):
    """Base exception for web scraping errors."""
    pass


def assert_complete_mass_reading(reading: "LiturgicalReading") -> "LiturgicalReading":
    """Require complete readings, including the second reading for Sunday Mass.

    A present second reading must also have nonblank reference and text.
    """
    from .state import LiturgicalReading  # local import for type/runtime check

    if not isinstance(reading, LiturgicalReading):
        raise ScraperError("Incomplete Mass readings: expected LiturgicalReading")

    required = (
        ("first_reading", reading.first_reading),
        ("psalm", reading.psalm),
        ("gospel", reading.gospel),
    )
    if reading.occasion == "mass" and reading.metadata.sunday_or_weekday == "Sunday":
        required += (("second_reading", reading.second_reading),)
    for name, entry in required:
        if entry is None:
            raise ScraperError(f"Incomplete Mass readings: missing required {name}")
        ref = (entry.reference or "").strip()
        text = (entry.text or "").strip()
        if not ref or not text:
            raise ScraperError(
                f"Incomplete Mass readings: required {name} has blank reference or text"
            )

    if reading.second_reading is not None:
        ref = (reading.second_reading.reference or "").strip()
        text = (reading.second_reading.text or "").strip()
        if not ref or not text:
            raise ScraperError(
                "Incomplete Mass readings: second_reading is present but incomplete"
            )
    return reading


class EvangelizeScraper:
    """
    Scraper for evangelizo.org - official Vatican daily readings source.
    
    Provides:
    - Daily Gospel reading
    - Gospel commentary
    - Feast information
    """
    
    BASE_URL = "https://vangelodelgiorno.org"
    API_BASE_URL = "https://publication.evangelizo.ws"
    LANG_CODE = "IT"
    TIMEOUT = 10
    MAX_RETRIES = 3
    RETRY_DELAY = 2  # seconds
    
    def __init__(self):
        """Initialize the Evangelizo scraper.

        ``EVANGELIZO_BASE_URL`` overrides the publication API base (fixtures/CI).
        """
        if not HAS_HTTPX:
            raise ScraperError(
                "httpx is required for Evangelizo scraper. "
                "Install with: pip install httpx"
            )
        if not HAS_BS4:
            logger.warning("beautifulsoup4 not available; HTML fallback disabled")
        override = os.environ.get("EVANGELIZO_BASE_URL", "").strip()
        if override:
            self.API_BASE_URL = override.rstrip("/")
    
    async def fetch_daily_gospel(self, date: Optional[datetime] = None) -> dict:
        """
        Fetch daily Gospel reading from evangelizo.org.
        
        Args:
            date: Target date (defaults to today)
            
        Returns:
            Dictionary with Gospel text, reference, commentary
            
        Raises:
            ScraperError: If scraping fails after retries
        """
        if date is None:
            date = datetime.now()
        
        # Format: YYYY-MM-DD
        date_str = date.strftime("%Y-%m-%d")
        api_url = (
            f"{self.API_BASE_URL}/{self.LANG_CODE}/days/{date_str}"
            "?include=readings,commentary"
        )
        
        for attempt in range(self.MAX_RETRIES):
            try:
                async with httpx.AsyncClient(timeout=self.TIMEOUT) as client:
                    logger.info(
                        "Scraping request: GET %s (attempt %s/%s)",
                        api_url,
                        attempt + 1,
                        self.MAX_RETRIES
                    )
                    response = await client.get(api_url, follow_redirects=True)
                    logger.info(
                        "Scraping response: %s %s",
                        response.status_code,
                        api_url
                    )
                    response.raise_for_status()

                    payload = response.json()
                    return self._parse_daily_gospel_api(payload, date_str)
            
            except (httpx.HTTPError, httpx.RequestError, OSError) as e:
                logger.warning(
                    "Scraping error: %s (attempt %s/%s)",
                    e,
                    attempt + 1,
                    self.MAX_RETRIES
                )
                if attempt < self.MAX_RETRIES - 1:
                    await asyncio.sleep(self.RETRY_DELAY)
                    continue
                raise ScraperError(
                    f"Failed to fetch from {api_url} after {self.MAX_RETRIES} attempts: {e}"
                ) from e
        
        raise ScraperError("Unexpected error in Evangelizo scraper")

    def _parse_daily_gospel_api(self, payload: dict, date_str: str) -> dict:
        """
        Parse JSON payload from publication.evangelizo.ws.

        Expected structure:
            data.readings[]  – list of readings with book_type in
                               {"reading", "psalm", "gospel"}
            data.liturgy     – liturgical title/description
            data.commentary  – daily commentary with author
        """
        if not isinstance(payload, dict):
            raise ScraperError(
                f"Malformed upstream payload schema/shape for {date_str}: expected object"
            )
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            raise ScraperError(
                f"Malformed upstream data schema/shape for {date_str}: expected object"
            )
        readings = data.get("readings", [])
        if not isinstance(readings, list):
            raise ScraperError(
                f"Malformed upstream readings schema/shape for {date_str}: expected list"
            )

        # Strip inline verse markers such as [[Ex 17,3]]
        def _strip_markers(text: str) -> str:
            return re.sub(r'\[\[.*?\]\]', '', text or "").strip()

        def _parse_entry(r: dict) -> dict:
            if not isinstance(r, dict):
                raise ScraperError(
                    f"Malformed upstream reading schema/shape for {date_str}"
                )
            book = r.get("book") or {}
            if not isinstance(book, dict):
                raise ScraperError(
                    f"Malformed upstream book schema/shape for {date_str}"
                )
            book_title = book.get("full_title") or ""
            if book_title is not None and not isinstance(book_title, str):
                raise ScraperError(
                    f"Malformed upstream book schema/shape for {date_str}"
                )
            reference_displayed = r.get("reference_displayed")
            if reference_displayed is None:
                reference_displayed = ""
            elif not isinstance(reference_displayed, str):
                raise ScraperError(
                    f"Malformed upstream reference_displayed schema/shape for {date_str}"
                )
            reading_code = r.get("reading_code")
            if reading_code is None:
                reading_code = ""
            elif not isinstance(reading_code, str):
                raise ScraperError(
                    f"Malformed upstream reading_code schema/shape for {date_str}"
                )
            title = r.get("title")
            if title is None:
                title = book_title
            elif not isinstance(title, str):
                raise ScraperError(
                    f"Malformed upstream title schema/shape for {date_str}"
                )
            reference = f"{book_title} {reference_displayed}".strip()
            return {
                "reference": reference,
                "reading_code": reading_code,
                "title": title or book_title,
                "text": _strip_markers(r.get("text") if isinstance(r.get("text"), str) else ""),
                "audio_url": r.get("audio_url"),
            }

        # book_type describes the biblical book, not always its liturgical role.
        # Evangelizo can label a responsorial canticle (e.g. the Magnificat)
        # as a gospel or reading while supplying its responsorial chorus.
        entries = [r for r in readings if isinstance(r, dict)]
        psalm_entry = next((r for r in entries if r.get("book_type") == "psalm"), None)
        if psalm_entry is None:
            candidates = [
                (i, r) for i, r in enumerate(entries)
                if r.get("book_type") in {"reading", "gospel"}
                and isinstance(r.get("chorus"), str)
                and r["chorus"].strip()
            ]
            if len(candidates) > 1:
                raise ScraperError(f"Ambiguous responsorial canticle for {date_str}")
            if candidates:
                index, canticle = candidates[0]
                first_reading_present = any(
                    r.get("book_type") == "reading" for r in entries[:index]
                )
                remaining_gospels = [
                    i for i, r in enumerate(entries)
                    if i != index and r.get("book_type") == "gospel"
                ]
                if (
                    not first_reading_present
                    or len(remaining_gospels) != 1
                    or remaining_gospels[0] <= index
                ):
                    raise ScraperError(f"Ambiguous responsorial canticle for {date_str}")
                psalm_entry = canticle

        # A canticle must never also become a plain reading or the Gospel.
        plain_readings = [
            r for r in entries if r is not psalm_entry and r.get("book_type") == "reading"
        ]
        gospel_entry = next(
            (r for r in entries if r is not psalm_entry and r.get("book_type") == "gospel"),
            None,
        )

        if not gospel_entry:
            raise ScraperError(f"No gospel reading found for {date_str}")
        if not plain_readings:
            raise ScraperError(f"No first reading found for {date_str}")
        if not psalm_entry:
            raise ScraperError(f"No psalm reading found for {date_str}")

        first_reading  = _parse_entry(plain_readings[0])
        second_reading = _parse_entry(plain_readings[1]) if len(plain_readings) >= 2 else None
        psalm = _parse_entry(psalm_entry)
        psalm["chorus"] = psalm_entry.get("chorus") or ""
        gospel = _parse_entry(gospel_entry)

        for name, entry in (
            ("first_reading", first_reading),
            ("psalm", psalm),
            ("gospel", gospel),
        ):
            if not (entry.get("reference") or "").strip() or not (entry.get("text") or "").strip():
                raise ScraperError(
                    f"Incomplete Mass readings from upstream: blank {name} for {date_str}"
                )

        # Liturgical metadata
        liturgy_block = data.get("liturgy") or {}
        if liturgy_block is not None and not isinstance(liturgy_block, dict):
            raise ScraperError(
                f"Malformed upstream liturgy metadata schema/shape for {date_str}"
            )
        raw_title = data.get("liturgic_title")
        if raw_title is None:
            raw_title = liturgy_block.get("title") if isinstance(liturgy_block, dict) else None
        if raw_title is None:
            liturgic_title = ""
        elif not isinstance(raw_title, str):
            raise ScraperError(
                f"Malformed upstream liturgic_title schema/shape for {date_str}"
            )
        else:
            liturgic_title = raw_title
        date_displayed = data.get("date_displayed") or ""
        if date_displayed is not None and not isinstance(date_displayed, str):
            raise ScraperError(
                f"Malformed upstream date_displayed schema/shape for {date_str}"
            )

        # Commentary
        commentary_text   = ""
        commentary_author = ""
        commentary_source = ""
        commentary_data = data.get("commentary")
        if commentary_data is not None:
            if not isinstance(commentary_data, dict):
                raise ScraperError(
                    f"Malformed upstream commentary schema/shape for {date_str}"
                )
            description = commentary_data.get("description")
            commentary_text = _strip_markers(
                description if isinstance(description, str) else ""
            )
            commentary_source = commentary_data.get("source") or ""
            author = commentary_data.get("author") or {}
            if not isinstance(author, dict):
                raise ScraperError(
                    f"Malformed upstream commentary schema/shape for {date_str}"
                )
            commentary_author = author.get("name") or ""

        result: dict = {
            "source": "evangelizo.ws",
            "date": date_str,
            "date_displayed": date_displayed,
            "liturgic_title": liturgic_title,
            # Top-level gospel fields kept for backward compatibility
            "gospel_reference": gospel["reference"],
            "gospel_text": gospel["text"],
            "commentary": commentary_text,
            "commentary_author": commentary_author,
            "commentary_source": commentary_source,
            "scraped_at": datetime.now().isoformat(),
        }

        result["first_reading"] = first_reading
        result["psalm"] = psalm
        if second_reading:
            result["second_reading"] = second_reading
        result["gospel"] = gospel

        return result


async def fetch_liturgical_data(
    date: Optional[datetime] = None,
    include_evangelizo: bool = True
) -> dict:
    """
    Fetch liturgical data from available sources.
    
    This is the main entry point for web scraping.
    
    Args:
        date: Target date (defaults to today)
        include_evangelizo: Whether to scrape evangelizo.org
        
    Returns:
        Dictionary with all available liturgical data
    """
    if date is None:
        date = datetime.now()

    logger.info(f"[fetch_liturgical_data] Start: date={date.strftime('%Y-%m-%d')}, include_evangelizo={include_evangelizo}")

    tasks = []

    if include_evangelizo:
        try:
            logger.info("[fetch_liturgical_data] Adding Evangelizo scraper task")
            scraper = EvangelizeScraper()
            tasks.append(scraper.fetch_daily_gospel(date))
        except ScraperError as e:
            logger.warning(f"[fetch_liturgical_data] Evangelizo scraper unavailable: {e}")

    if not tasks:
        logger.error("[fetch_liturgical_data] No scrapers available. Aborting.")
        raise ScraperError(
            "No scrapers available. Install httpx and beautifulsoup4"
        )

    logger.info(f"[fetch_liturgical_data] Running {len(tasks)} scraper tasks in parallel")
    results = await asyncio.gather(*tasks, return_exceptions=True)

    merged = {
        "date": date.strftime("%Y-%m-%d"),
        "sources": {}
    }

    for result in results:
        if isinstance(result, Exception):
            logger.warning(f"[fetch_liturgical_data] Scraper task failed: {result}")
            continue  # Skip failed sources

        source_name = result.get("source", "unknown")
        logger.info(f"[fetch_liturgical_data] Merged result from source: {source_name}")
        merged["sources"][source_name] = result

    if not merged["sources"]:
        raise ScraperError(
            f"No liturgical data from any source for {date.strftime('%Y-%m-%d')}"
        )

    logger.info(f"[fetch_liturgical_data] Returning merged result with sources: {list(merged['sources'].keys())}")
    return merged
