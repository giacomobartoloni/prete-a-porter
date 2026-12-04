"""Deterministic liturgical retrieval, cache and metadata validation."""

import json
from datetime import date, datetime, timedelta
from typing import Optional, Literal
import logging

from .state import (
    LiturgicalReading,
    LiturgicalMetadata,
    Reading
)
from .cache import LiturgyCache
from .scrapers import (
    fetch_liturgical_data,
    ScraperError,
    assert_complete_mass_reading,
)

logger = logging.getLogger(__name__)


class LiturgyAgent:
    """Retrieve and validate structured liturgical data without an LLM."""

    def __init__(self, cache_db_path: str | None = None):
        self.cache = LiturgyCache(db_path=cache_db_path)

    async def get_daily_readings(
        self,
        date: Optional[str] = None
    ) -> dict:
        """
        Get Mass readings for a specific date.
        
        Args:
            date: ISO format date string (YYYY-MM-DD), defaults to today
            
        Returns:
            Dictionary with readings and metadata
        """
        if date is None:
            target_date = datetime.now()
        else:
            target_date = datetime.fromisoformat(date)
        
        logger.info("Looking for cached readings: date=%s, occasion=mass", target_date.strftime("%Y-%m-%d"))
        # Try cache first (poisoned/incomplete rows are treated as misses)
        cached = self.cache.get(
            target_date.strftime("%Y-%m-%d"),
            "mass"
        )
        if cached:
            logger.info("Cache hit for readings: returning cached data.")
            return {
                "status": "success",
                "data": cached.model_dump(mode="json"),
                "source": "cache"
            }
        
        logger.info("Cache miss: scraping external sources for readings.")
        # Fetch from web sources
        try:
            scraped_data = await fetch_liturgical_data(target_date)
            
            # Create LiturgicalReading from scraped data
            reading = self._build_reading_from_scraped(
                scraped_data,
                target_date
            )
            
            # Cache the result
            self.cache.set(reading)
            logger.info("Scraped readings cached successfully.")
            
            return {
                "status": "success",
                "data": reading.model_dump(mode="json"),
                "source": "web"
            }
        
        except ScraperError as e:
            logger.error(f"Scraping error: {e}")
            return {
                "status": "error",
                "error": str(e),
                "message": "Could not fetch readings from web sources"
            }
    
    async def get_occasion_readings(
        self,
        occasion: Literal["marriage", "baptism", "funeral"]
    ) -> dict:
        """
        Get readings for special occasions.
        
        Args:
            occasion: Type of occasion (marriage, baptism, funeral)
            
        Returns:
            Dictionary with occasion-specific readings
        """
        # Load from lectionary files
        lectionary_data = self._load_lectionary(occasion)
        
        if not lectionary_data:
            return {
                "status": "error",
                "error": f"No readings found for occasion: {occasion}"
            }
        
        return {
            "status": "success",
            "data": lectionary_data,
            "source": "lectionary"
        }
    
    def _load_lectionary(self, occasion: str) -> Optional[dict]:
        """
        Load lectionary data from JSON file.
        
        Args:
            occasion: Occasion type (marriage, baptism, funeral)
            
        Returns:
            Dictionary with lectionary data or None
        """
        try:
            import importlib.resources as resources
            
            # Try Python 3.9+ syntax
            try:
                files = resources.files("liturgy_agent").joinpath(
                    f"lectionaries/{occasion}_readings.json"
                )
                data = json.loads(files.read_text())
            except (AttributeError, TypeError):
                # Fallback for Python 3.7-3.8
                import importlib
                module = importlib.import_module("liturgy_agent")
                file_path = (
                    module.__path__[0] +
                    f"/lectionaries/{occasion}_readings.json"
                )
                with open(file_path, 'r') as f:
                    data = json.load(f)
            
            return data
        
        except Exception as e:
            logger.error(f"Error loading lectionary {occasion}: {e}")
            return None
    
    # -----------------------------------------------------------------
    # Season / colour inference helpers
    # -----------------------------------------------------------------

    _SEASON_KEYWORDS: dict = {
        "Advent":    ["avvento", "advent"],
        "Christmas": ["natale", "christmas", "epifania", "epiphany"],
        "Lent":      ["quaresima", "lent", "ceneri", "ash"],
        "Easter":    ["pasqua", "easter", "pentecoste", "pentecost"],
    }

    _SEASON_COLORS: dict = {
        "Advent":    "Purple",
        "Christmas": "White",
        "Lent":      "Purple",
        "Easter":    "White",
        "Ordinary":  "Green",
    }

    # Title-based feast colour exceptions (not a full diocesan calendar).
    _FEAST_COLOR_EXCEPTIONS: tuple[tuple[tuple[str, ...], str], ...] = (
        (("pentecost", "pentecoste"), "Red"),
    )

    @staticmethod
    def first_advent_sunday(year: int) -> date:
        """Return the First Sunday of Advent (Sunday on or before 3 December)."""
        dec3 = date(year, 12, 3)
        return dec3 - timedelta(days=(dec3.weekday() + 1) % 7)

    def liturgical_year_cycle(self, day: date) -> Literal["A", "B", "C"]:
        """Return A/B/C for ``day``, advancing at First Advent Sunday.

        Uses the existing mapping ``["C", "A", "B"][year % 3]`` against the
        civil year of the Advent that opened the current liturgical year,
        shifted by one so Advent 2026 is Year B.
        """
        advent_this_year = self.first_advent_sunday(day.year)
        advent_year = day.year if day >= advent_this_year else day.year - 1
        # A/B/C for the liturgical year opened by Advent of ``advent_year``.
        # Advent 2026 → B (USCCB). Same three-letter set as the prior civil-year table.
        return ["A", "B", "C"][advent_year % 3]  # type: ignore[return-value]

    def _infer_season(self, liturgic_title: str) -> str:
        """Infer liturgical season from the Italian/English liturgic title.

        Season/colour inference remains title-based and limited: unsupported
        feast metadata is not certified as an authoritative calendar.
        """
        if not isinstance(liturgic_title, str):
            raise ScraperError(
                "Malformed upstream liturgic_title schema/shape for metadata inference"
            )
        lower = liturgic_title.lower()
        for season, keywords in self._SEASON_KEYWORDS.items():
            if any(kw in lower for kw in keywords):
                return season
        return "Ordinary"

    def infer_liturgical_color(self, season: str, liturgic_title: str) -> str:
        """Map season to colour, applying explicit supported feast exceptions."""
        if not isinstance(liturgic_title, str):
            raise ScraperError(
                "Malformed upstream liturgic_title schema/shape for metadata inference"
            )
        lower = liturgic_title.lower()
        for keywords, color in self._FEAST_COLOR_EXCEPTIONS:
            if any(kw in lower for kw in keywords):
                return color
        return self._SEASON_COLORS.get(season, "Green")

    def _build_reading_from_scraped(
        self,
        scraped: dict,
        date: datetime
    ) -> LiturgicalReading:
        """
        Build LiturgicalReading from scraped data.

        Expects the structure produced by fetch_liturgical_data():
            {
                "date": "YYYY-MM-DD",
                "sources": {
                    "evangelizo.ws": {
                        "liturgic_title": str,
                        "first_reading":  {"reference": str, "text": str, ...},
                        "psalm":          {"reference": str, "text": str, "chorus": str, ...},
                        "second_reading": {"reference": str, "text": str, ...},  # optional
                        "gospel":         {"reference": str, "text": str, ...},
                        ...
                    }
                }
            }

        Args:
            scraped: Dictionary with scraped data from multiple sources
            date: Target date

        Returns:
            LiturgicalReading object ready for caching
        """
        if not isinstance(scraped, dict):
            raise ScraperError("Malformed scraped payload schema/shape: expected object")
        sources = scraped.get("sources", {})
        if not isinstance(sources, dict):
            raise ScraperError("Malformed scraped sources schema/shape: expected object")
        if not sources:
            raise ScraperError("No liturgical data from any source")
        ev = sources.get("evangelizo.ws", {})
        if not isinstance(ev, dict):
            raise ScraperError("Malformed evangelizo.ws source schema/shape: expected object")

        def _reading(entry: dict, reading_type: str) -> Reading:
            if not isinstance(entry, dict):
                raise ScraperError(
                    f"Malformed upstream reading schema/shape for {reading_type}"
                )
            ref = entry.get("reference", "")
            text = entry.get("text", "")
            if not isinstance(ref, str) or not isinstance(text, str):
                raise ScraperError(
                    f"Malformed upstream reading schema/shape for {reading_type}"
                )
            return Reading(
                reference=ref,
                text=text,
                type=reading_type,
            )

        # Required readings
        first_reading = _reading(ev.get("first_reading", {}), "First")
        psalm         = _reading(ev.get("psalm", {}),         "Psalm")
        gospel        = _reading(ev.get("gospel", {}),        "Gospel")

        # Optional second reading
        second_reading: Optional[Reading] = None
        if ev.get("second_reading"):
            second_reading = _reading(ev["second_reading"], "Second")

        # Infer season and colour from liturgical title (title-based, limited).
        liturgic_title = ev.get("liturgic_title", "")
        if liturgic_title is None:
            liturgic_title = ""
        season = self._infer_season(liturgic_title)
        color = self.infer_liturgical_color(season, liturgic_title)
        year_cycle = self.liturgical_year_cycle(date.date())

        # Build metadata
        metadata = LiturgicalMetadata(
            date=date.strftime("%Y-%m-%d"),
            occasion="mass",
            season=season,
            color=color,
            year_cycle=year_cycle,
            sunday_or_weekday="Sunday" if date.weekday() == 6 else "Weekday",
        )

        reading = LiturgicalReading(
            date=date.strftime("%Y-%m-%d"),
            occasion="mass",
            metadata=metadata,
            first_reading=first_reading,
            psalm=psalm,
            second_reading=second_reading,
            gospel=gospel,
            alleluia_verse=None,
            cached_at=datetime.now(),
            source=ev.get("source", "evangelizo.ws"),
        )
        return assert_complete_mass_reading(reading)
