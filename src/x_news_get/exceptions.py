class TwitterAPIError(RuntimeError):
    """Base error for Twitter API45 requests."""


class TwitterAPIAuthError(TwitterAPIError):
    """Raised when RapidAPI authentication fails."""


class TwitterAPIRateLimitError(TwitterAPIError):
    """Raised when rate-limit retries are exhausted."""


class TwitterAPIResponseError(TwitterAPIError):
    """Raised for malformed or unsuccessful API responses."""
