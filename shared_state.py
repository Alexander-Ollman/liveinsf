"""
Shared state variables for the house-hunting application.
This module holds variables that need to be accessed across modules
to avoid circular import issues.
"""

# Global flag to track if scraping is active
scraping_active = False

# Global variable to track scraping threads
scraping_threads = [] 