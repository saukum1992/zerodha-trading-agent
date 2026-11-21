from abc import ABC, abstractmethod
import pandas as pd

class BaseStrategy(ABC):
    """
    Abstract base class for all algorithmic trading strategies.
    Every strategy must implement `generate_signals(df)`.
    """
    def __init__(self, name: str):
        self.name = name

    @abstractmethod
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Takes an OHLCV dataframe and appends:
        - 'signal': 1 for BUY, -1 for SELL / Short, 0 for HOLD
        """
        pass
