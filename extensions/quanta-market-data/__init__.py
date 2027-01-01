"""Market data: candle types (candle, candle batch, candle series), schema adaptation, validation, filters, aggregation,
gap and duplicate detection, Parquet / CSV / Hugging Face sources and replay. Domain vocabulary lives here, not in the core."""
from .nodes.analysis import IntervalAggregator, CandleStatistics, MissingCandleDetector, DuplicateDetector
from .nodes.core import (BatchConstructor, BatchUnpack, CandleConstructor, CandleUnpack, CandleValidator, SchemaAdapter)
from .nodes.filters import (CandlePreview, CandleSeriesBuilder, CandleSort, DateRangeFilter, SeriesUnpack, SymbolFilter)
from .nodes.model import CANDLE, CANDLE_TYPE, CANDLES, CANDLES_TYPE, SERIES_TYPE
from .nodes.sources import CsvCandleSource, HubCandleSource, HubDatasetInspect, ParquetCandleSource
from .nodes.stream import CandleBatchPlayer, CandleStream, MarketReplay

NODES = [CandleConstructor, CandleUnpack, BatchConstructor, BatchUnpack, SchemaAdapter, CandleValidator, CandleSort,
         SymbolFilter, DateRangeFilter, IntervalAggregator, CandleStatistics, MissingCandleDetector, DuplicateDetector,
         CandleSeriesBuilder, SeriesUnpack, CandlePreview, ParquetCandleSource, CsvCandleSource, HubDatasetInspect,
         HubCandleSource, MarketReplay, CandleBatchPlayer, CandleStream]


def register(api):
    api.register_type(CANDLE_TYPE)
    api.register_type(CANDLES_TYPE)
    api.register_type(SERIES_TYPE)
    api.register_nodes(*NODES)
