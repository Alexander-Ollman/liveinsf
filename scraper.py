from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from bs4 import BeautifulSoup
import pandas as pd
import sqlite3
import threading
import time
import random
import re
import os
from datetime import datetime, timedelta
import queue
import json
import shared_state  # Import the shared state module
import difflib  # For sequence matching

# No longer needed: from app import scraping_active

def extract_unit_number(text):
    """Extract unit number from text using various patterns."""
    if not text or pd.isna(text):
        return None
    
    text = str(text)
    
    # Common unit number patterns
    patterns = [
        r'(?i)unit\s*#?\s*([a-z0-9-]+)',         # Unit 123, Unit #123
        r'(?i)apt\s*#?\s*([a-z0-9-]+)',          # Apt 123, Apt #123
        r'(?i)#\s*([a-z0-9-]+)',                 # #123
        r'(?i)number\s*([a-z0-9-]+)',            # Number 123
        r'(?i)[^\w](\d+[a-z]?)\s*$',             # Ending in number/letter combo
        r'(?i)\s-\s*([a-z0-9]+)$',               # - 123 at the end
        r'(?i).*\b(\d{2,3}[a-z]?)\b(?!.*street)' # 2-3 digit number not part of "street"
    ]
    
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            unit = match.group(1).upper()
            # Clean up the unit number
            unit = re.sub(r'[^\w]', '', unit)
            return unit
    
    return None

def normalize_address(address):
    """Normalize address by removing unit numbers and standardizing format."""
    if not address or pd.isna(address):
        return ""
    
    # Convert to string and uppercase
    address = str(address).upper()
    
    # Remove unit numbers and common prefixes/suffixes
    address = re.sub(r'(?i)unit\s*#?\s*[a-z0-9-]+', '', address)
    address = re.sub(r'(?i)apt\s*#?\s*[a-z0-9-]+', '', address)
    address = re.sub(r'(?i)#\s*[a-z0-9-]+', '', address)
    address = re.sub(r'(?i)\b(UNIT|APT|APARTMENT|SUITE)\b.*', '', address)
    
    # Standardize common address parts
    address = re.sub(r'(?i)\bST\b', 'STREET', address)
    address = re.sub(r'(?i)\bAVE\b', 'AVENUE', address)
    address = re.sub(r'(?i)\bRD\b', 'ROAD', address)
    address = re.sub(r'(?i)\bBLVD\b', 'BOULEVARD', address)
    
    # Remove all special characters and extra spaces
    address = re.sub(r'[^\w\s]', ' ', address)
    address = re.sub(r'\s+', ' ', address).strip()
    
    # Extract just the street number and name (first part of address)
    parts = address.split()
    if len(parts) >= 2 and parts[0].isdigit():
        # Just keep the street number and first word of street name for more aggressive matching
        return f"{parts[0]} {parts[1]}"
    
    return address

def compute_address_similarity(addr1, addr2):
    """
    Compute similarity score between two addresses.
    Returns a float between 0 (completely different) and 1 (identical).
    """
    if not addr1 or not addr2:
        return 0
        
    # Normalize both addresses
    addr1 = normalize_address(addr1)
    addr2 = normalize_address(addr2)
    
    # If either address is empty after normalization, return 0
    if not addr1 or not addr2:
        return 0
    
    # If exact match after normalization, return 1
    if addr1 == addr2:
        return 1
    
    # Extract street number and street name
    addr1_parts = addr1.split()
    addr2_parts = addr2.split()
    
    # If either address doesn't have enough parts, use basic comparison
    if len(addr1_parts) < 2 or len(addr2_parts) < 2:
        # Check for substring match
        if addr1 in addr2 or addr2 in addr1:
            return 0.8
        
        # Try sequence matching
        seq_ratio = difflib.SequenceMatcher(None, addr1, addr2).ratio()
        if seq_ratio > 0.7:
            return seq_ratio
            
        return 0
    
    # Compare street numbers - must match for high similarity
    if addr1_parts[0] != addr2_parts[0]:
        return 0
    
    # Compare first word of street name
    if addr1_parts[1] == addr2_parts[1]:
        # Calculate sequence match for the full address
        seq_ratio = difflib.SequenceMatcher(None, addr1, addr2).ratio()
        return max(0.9, seq_ratio)  # At least 0.9 if street number and first word match
        
    # Calculate Levenshtein distance and convert to similarity score
    max_len = max(len(addr1), len(addr2))
    if max_len > 0:
        lev_distance = levenshtein_distance(addr1, addr2)
        lev_similarity = 1.0 - (lev_distance / max_len)
        
        # If the first parts match and Levenshtein similarity is good
        if lev_similarity > 0.7:
            return lev_similarity
    
    # Return lower score if only street number matches
    return 0.6

def levenshtein_distance(s1, s2):
    """
    Calculate the Levenshtein distance between two strings.
    This measures the minimum number of single-character edits needed
    to change one string into another.
    """
    if len(s1) < len(s2):
        return levenshtein_distance(s2, s1)

    # len(s1) >= len(s2)
    if len(s2) == 0:
        return len(s1)

    previous_row = range(len(s2) + 1)
    for i, c1 in enumerate(s1):
        current_row = [i + 1]
        for j, c2 in enumerate(s2):
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (c1 != c2)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row

    return previous_row[-1]

def get_similar_listings(conn, listing, similarity_threshold=0.8):
    """
    Find similar listings in the database based on address similarity.
    Returns a list of similar listings and their similarity scores.
    """
    cursor = conn.cursor()
    
    # Get the address to compare
    current_address = listing.get('Address', '')
    
    if not current_address:
        return []
        
    # Normalize the current address
    normalized_address = normalize_address(current_address)
    
    # Extract the street number for faster filtering
    street_num = ''
    parts = normalized_address.split()
    if parts and parts[0].isdigit():
        street_num = parts[0]
    
    # If we have a street number, use it to filter potential matches
    if street_num:
        # Find addresses with the same street number
        cursor.execute("""
            SELECT id, title, address, unit, duplicate_key 
            FROM listings 
            WHERE address LIKE ?
        """, (f"{street_num}%",))
    else:
        # If no street number, get all listings (less efficient)
        cursor.execute("SELECT id, title, address, unit, duplicate_key FROM listings")
    
    potential_matches = cursor.fetchall()
    similar_listings = []
    
    for db_listing in potential_matches:
        try:
            db_id, db_title, db_address, db_unit, db_key = db_listing
            
            # Skip if database address is empty
            if not db_address:
                continue
                
            # Compute similarity
            similarity = compute_address_similarity(current_address, db_address)
            
            # If exceeds threshold, add to similar listings
            if similarity >= similarity_threshold:
                similar_listings.append({
                    'id': db_id,
                    'title': db_title,
                    'address': db_address,
                    'unit': db_unit,
                    'duplicate_key': db_key,
                    'similarity': similarity
                })
        except Exception as e:
            print(f"Error comparing listing: {e}")
    
    # Sort by similarity (highest first)
    similar_listings.sort(key=lambda x: x['similarity'], reverse=True)
    
    return similar_listings

def get_listing_key(listing):
    """Extract a unique key from a listing for duplicate detection."""
    # Get address or empty string if None
    address = listing.get('Address', "")
    if pd.isna(address):
        address = ""
    address = normalize_address(address)
    
    # Try to get unit from various sources
    unit = None
    if 'Unit' in listing and not pd.isna(listing.get('Unit')):
        unit = str(listing.get('Unit')).upper()
    else:
        # Try to extract from title or address
        title = listing.get('Title', "")
        if pd.isna(title):
            title = ""
        unit = extract_unit_number(title) or extract_unit_number(address)
    
    unit = str(unit).upper() if unit else ""
    
    # Special case for Page Street units
    if "400 PAGE" in address.upper() and unit:
        return f"400 PAGE ST UNIT {unit}"
    
    # Special case for Buchanan St units
    if "520 BUCHANAN" in address.upper() and unit:
        return f"520 BUCHANAN ST UNIT {unit}"
    
    # Special case for Redfin listings - include link in the key for uniqueness
    if (listing.get('source') == 'Redfin' or listing.get('Source') == 'Redfin'):
        # Extract unique part of the URL (the listing ID) if link is available
        link = listing.get('Link', '')
        if link:
            url_parts = link.split('/')
            listing_id = url_parts[-1] if url_parts else ''
            
            # Use address + unit + listing ID to ensure uniqueness
            key = f"{address} {unit} REDFIN-{listing_id}".strip()
            
            # If the key is empty or just contains REDFIN- (no ID extracted), use a fallback
            if not key or key == "REDFIN-":
                key = f"REDFIN-LISTING-{link}"
            
            return key
        else:
            # If no link, use title or a generic key with timestamp to ensure uniqueness
            title = listing.get('Title', '')
            if title:
                return f"REDFIN-TITLE-{title}"
            else:
                # Last resort - use timestamp for uniqueness
                timestamp = datetime.now().strftime('%Y%m%d%H%M%S%f')
                return f"REDFIN-UNKNOWN-{timestamp}"
    
    # Use the title as a fallback when address is empty or generic
    if not address or "NEAR" in address:
        title = listing.get('Title', "")
        if pd.isna(title):
            title = ""
        title = re.sub(r'[^\w\s]', '', title.upper())
        title = re.sub(r'\s+', ' ', title).strip()
        if title:
            return title
    
    # Otherwise use address + unit
    return f"{address} {unit}".strip()

def setup_database():
    """Set up the SQLite database with the necessary tables."""
    conn = sqlite3.connect('listings.db', check_same_thread=False)
    
    # Make sure rows can be accessed by name
    conn.row_factory = sqlite3.Row
    
    cursor = conn.cursor()
    
    # Create listings table if it doesn't exist
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS listings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT,
        price TEXT,
        neighborhood TEXT,
        link TEXT,
        address TEXT,
        unit TEXT,
        first_seen TEXT,
        source TEXT,
        duplicate_key TEXT,
        bedrooms INTEGER,
        bathrooms REAL,
        url TEXT,
        description TEXT,
        image_url TEXT,
        added_date TIMESTAMP,
        status TEXT,
        last_updated TIMESTAMP,
        post_date TEXT,
        listing_age TEXT,
        source_urls TEXT,
        similar_addresses TEXT
    )
    ''')
    
    # Create an index on duplicate_key for faster lookups
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_duplicate_key ON listings (duplicate_key)')
    cursor.execute('CREATE INDEX IF NOT EXISTS idx_url ON listings (url)')
    
    # Check for columns that might be missing
    columns = [column[1] for column in cursor.execute("PRAGMA table_info(listings)").fetchall()]
    
    # Add any missing columns
    expected_columns = {
        'bedrooms': 'INTEGER',
        'bathrooms': 'REAL',
        'url': 'TEXT',
        'description': 'TEXT',
        'image_url': 'TEXT',
        'added_date': 'TIMESTAMP',
        'neighborhood': 'TEXT',
        'link': 'TEXT',
        'unit': 'TEXT',
        'duplicate_key': 'TEXT',
        'status': 'TEXT',
        'last_updated': 'TIMESTAMP',
        'post_date': 'TEXT',
        'listing_age': 'TEXT',
        'source_urls': 'TEXT',
        'similar_addresses': 'TEXT'
    }
    
    # Add any missing columns
    for column, column_type in expected_columns.items():
        if column not in columns:
            cursor.execute(f"ALTER TABLE listings ADD COLUMN {column} {column_type}")
            print(f"Added missing column '{column}' to listings table with type {column_type}")
    
    conn.commit()
    return conn

def is_duplicate_listing(conn, listing, log_callback=None):
    """Check if a listing is a duplicate in the database and return the existing listing if found."""
    cursor = conn.cursor()
    
    # Generate the duplicate key
    duplicate_key = get_listing_key(listing)
    
    # Debug: Log the duplicate key being checked and listing details
    if log_callback and (listing.get('source') == 'Redfin' or listing.get('Source') == 'Redfin'):
        log_callback(f"[Redfin Debug] Checking duplicate key: '{duplicate_key}'")
        log_callback(f"[Redfin Debug] Title: '{listing.get('Title', 'N/A')}'")
        log_callback(f"[Redfin Debug] Address: '{listing.get('Address', 'N/A')}'")
        log_callback(f"[Redfin Debug] Link: '{listing.get('Link', 'N/A')}'")
    
    # Check if the key exists in the database
    cursor.execute("SELECT id, title, price, address, unit, url, link, source, source_urls FROM listings WHERE duplicate_key = ?", (duplicate_key,))
    result = cursor.fetchone()
    
    if result:
        # Convert SQLite row to dictionary
        try:
            existing_data = dict(result)
        except TypeError:
            # Fallback for non-Row objects
            columns = ['id', 'title', 'price', 'address', 'unit', 'url', 'link', 'source', 'source_urls']
            existing_data = {columns[i]: result[i] for i in range(len(columns))}
        
        # Debug: Log the existing record that matched
        if log_callback and (listing.get('source') == 'Redfin' or listing.get('Source') == 'Redfin'):
            log_callback(f"[Redfin Debug] Found existing record - Title: '{existing_data.get('title', 'N/A')}'")
            log_callback(f"[Redfin Debug] Found existing record - Address: '{existing_data.get('address', 'N/A')}'")
        
        return True, existing_data
    
    # If no exact match, check for similar listings
    if listing.get('Address'):
        similar_listings = get_similar_listings(conn, listing, similarity_threshold=0.8)
        
        # If we found similar listings, consider the highest match as a duplicate
        if similar_listings:
            best_match = similar_listings[0]
            
            # Log the similar listing found
            if log_callback:
                log_callback(f"[Address Similarity] Found similar listing - '{best_match['address']}' (similarity: {best_match['similarity']:.2f})")
                log_callback(f"[Address Similarity] Original address: '{listing.get('Address')}', Best match: '{best_match['address']}'")
            
            # Get full listing details for the best match
            cursor.execute("SELECT id, title, price, address, unit, url, link, source, source_urls, similar_addresses FROM listings WHERE id = ?", (best_match['id'],))
            similar_result = cursor.fetchone()
            
            if similar_result:
                try:
                    existing_data = dict(similar_result)
                except TypeError:
                    columns = ['id', 'title', 'price', 'address', 'unit', 'url', 'link', 'source', 'source_urls', 'similar_addresses']
                    existing_data = {columns[i]: similar_result[i] for i in range(len(columns))}
                
                # Update the similar_addresses field to record this similarity match
                similar_addresses = {}
                try:
                    if existing_data.get('similar_addresses'):
                        similar_addresses = json.loads(existing_data.get('similar_addresses', '{}'))
                except (json.JSONDecodeError, TypeError):
                    similar_addresses = {}
                
                # Add this address as a similar address with similarity score
                source = listing.get('Source', listing.get('source', 'Unknown'))
                similar_addresses[source] = {
                    'address': listing.get('Address', ''),
                    'similarity': best_match['similarity']
                }
                
                # Update the similar_addresses field
                cursor.execute(
                    "UPDATE listings SET similar_addresses = ? WHERE id = ?",
                    (json.dumps(similar_addresses), best_match['id'])
                )
                conn.commit()
                
                return True, existing_data
    
    # Debug: Log when no duplicate is found
    if log_callback and (listing.get('source') == 'Redfin' or listing.get('Source') == 'Redfin'):
        log_callback(f"[Redfin Debug] No duplicate found for key: '{duplicate_key}'")
    
    # No duplicate found
    return False, None

def save_listing(conn, listing, log_callback=None):
    """Save a listing to the database. If it's a duplicate, update relevant fields and add source URL."""
    is_duplicate, existing_listing = is_duplicate_listing(conn, listing, log_callback)
    cursor = conn.cursor()
    duplicate_key = get_listing_key(listing)
    current_date = datetime.now().strftime('%Y-%m-%d')
    status = "New!"  # Default status for new listings
    
    # Ensure price exists - common for Craigslist and Apartments.com
    if not listing.get('Price') or listing.get('Price') == '':
        # Attempt to extract price from title if available - using a more flexible regex
        price_match = re.search(r'\$\s*(\d+(?:,\d+)*(?:\.\d+)?)', listing.get('Title', ''))
        if price_match:
            listing['Price'] = price_match.group(0)
        else:
            # Use a placeholder so it's visible in the UI
            listing['Price'] = '$0'
    
    # Clean price - keep only digits, commas, decimal points, and dollar sign
    if 'Price' in listing and listing['Price']:
        cleaned_price = re.sub(r'[^\d$,.]+', '', listing['Price'])
        # If it still doesn't look like a price, use default
        if not re.match(r'\$?\s*\d', cleaned_price):
            listing['Price'] = '$0'
        else:
            listing['Price'] = cleaned_price
    
    # Handle bedroom and bathroom values
    bedrooms = None
    if 'Bedrooms' in listing and listing['Bedrooms']:
        try:
            bedrooms = int(float(str(listing['Bedrooms']).strip()))
        except (ValueError, TypeError):
            bedrooms = None
    elif 'bedrooms' in listing and listing['bedrooms']:
        try:
            bedrooms = int(float(str(listing['bedrooms']).strip()))
        except (ValueError, TypeError):
            bedrooms = None
            
    bathrooms = None
    if 'Bathrooms' in listing and listing['Bathrooms']:
        try:
            bathrooms = float(str(listing['Bathrooms']).strip())
        except (ValueError, TypeError):
            bathrooms = None
    elif 'bathrooms' in listing and listing['bathrooms']:
        try:
            bathrooms = float(str(listing['bathrooms']).strip())
        except (ValueError, TypeError):
            bathrooms = None
    
    # If it's a duplicate, update the existing record with new source info
    if is_duplicate and existing_listing:
        # Get ID of the duplicate
        listing_id = existing_listing.get('id')
        
        # Check if we need to update the status
        cursor.execute("SELECT status FROM listings WHERE id = ?", (listing_id,))
        current_status = cursor.fetchone()[0] if cursor.fetchone() else ""
        
        # Check if we need to update the price
        cursor.execute("SELECT price FROM listings WHERE id = ?", (listing_id,))
        current_price = cursor.fetchone()[0] if cursor.fetchone() else ""
        
        # Get existing source URLs
        source_urls = {}
        try:
            cursor.execute("SELECT source_urls FROM listings WHERE id = ?", (listing_id,))
            source_urls_result = cursor.fetchone()
            if source_urls_result and source_urls_result[0]:
                source_urls = json.loads(source_urls_result[0])
        except (json.JSONDecodeError, TypeError) as e:
            if log_callback:
                log_callback(f"Error parsing source_urls: {e}")
        
        # Add the new source URL if it's different
        source = listing.get('Source', listing.get('source', 'Unknown'))
        if source:
            url = listing.get('Link', listing.get('url', ''))
            if url:
                source_urls[source] = url
        
        # Update the record with new information
        cursor.execute('''
        UPDATE listings 
        SET status = ?, last_updated = ?, source_urls = ? 
        WHERE id = ?
        ''', (current_status, current_date, json.dumps(source_urls), listing_id))
        
        # Update price if different and the new price is not $0
        new_price = listing.get('Price', '')
        if new_price and new_price != '$0' and new_price != current_price:
            cursor.execute('''
            UPDATE listings 
            SET price = ? 
            WHERE id = ?
            ''', (new_price, listing_id))
        
        conn.commit()
        if log_callback:
            log_callback(f"Updated existing listing: {existing_listing.get('title', 'N/A')} with source: {source}")
        
        return False  # Not a new listing
    # Not a new listing, but updated
    else:
        # Create initial source_urls JSON
        source_urls = {}
        if listing.get('Source') and (listing.get('Link') or listing.get('url')):
            source_urls[listing.get('Source')] = listing.get('Link', listing.get('url', ''))
        
        # Insert the new listing into the database
        cursor.execute('''
        INSERT INTO listings (
            title, price, neighborhood, link, address, unit, 
            first_seen, source, duplicate_key, url, status, image_url,
            post_date, listing_age, source_urls, bedrooms, bathrooms
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            listing.get('Title', ''),
            listing.get('Price', ''),
            listing.get('Neighborhood', ''),
            listing.get('Link', ''),
            listing.get('Address', ''),
            listing.get('Unit', ''),
            current_date,
            listing.get('Source', 'Unknown'),
            duplicate_key,
            listing.get('Link', ''),
            status,
            listing.get('Image_Url', ''),
            listing.get('Post_Date', ''),
            listing.get('Listing_Age', ''),
            json.dumps(source_urls),
            bedrooms,
            bathrooms
        ))
        
        conn.commit()
        if log_callback:
            log_callback(f"Added new listing: {listing.get('Title', 'N/A')}")
        return True  # New listing added

def export_to_excel(conn, filename='listings.xlsx'):
    """Export all listings from the database to an Excel file."""
    query = "SELECT title, price, neighborhood, link, address, unit, first_seen, source FROM listings"
    df = pd.read_sql_query(query, conn)
    df.to_excel(filename, index=False)
    return filename

def clean_database(conn):
    """Remove duplicates from the database."""
    cursor = conn.cursor()
    
    # Get the current count
    cursor.execute("SELECT COUNT(*) FROM listings")
    initial_count = cursor.fetchone()[0]
    
    # Find duplicates based on duplicate_key
    cursor.execute('''
    DELETE FROM listings 
    WHERE id NOT IN (
        SELECT MIN(id) 
        FROM listings 
        GROUP BY duplicate_key
    )
    ''')
    
    # Get the new count
    conn.commit()
    cursor.execute("SELECT COUNT(*) FROM listings")
    final_count = cursor.fetchone()[0]
    removed = initial_count - final_count
    
    return removed

def setup_chrome_driver():
    """Set up and return a configured Chrome driver."""
    options = Options()
    options.add_argument('--headless=new')
    options.add_argument('--no-sandbox')
    options.add_argument('--disable-dev-shm-usage')
    options.add_argument('--disable-blink-features=AutomationControlled')
    options.add_argument('--disable-extensions')
    options.add_argument('--disable-gpu')
    options.add_argument('--window-size=1920,1080')
    options.add_argument('--start-maximized')
    
    # Add custom headers that look more like a real browser
    options.add_argument('--user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36')
    options.add_argument('--accept-lang=en-US,en;q=0.9')
    options.add_argument('--accept=text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8')
    
    driver = webdriver.Chrome(options=options)
    
    # This helps prevent detection
    driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    driver.execute_script("Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']})")
    driver.execute_script("Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]})")
    
    return driver

def check_deleted_listings(db_conn, log_callback=None):
    """Check if any Craigslist listings have been deleted and move them to recently_removed table."""
    if log_callback:
        log_callback("[Craigslist] Checking for deleted listings...")
    
    conn = db_conn
    cursor = conn.cursor()
    
    # Get all Craigslist listings from the database
    cursor.execute("SELECT id, title, price, address, url, link, neighborhood, image_url FROM listings WHERE source = 'Craigslist'")
    listings = cursor.fetchall()
    
    # Initialize counters
    checked_count = 0
    removed_count = 0
    driver = None
    
    try:
        # Only initialize the driver if we have listings to check
        if listings:
            driver = setup_chrome_driver()
        
        for listing in listings:
            listing_id = listing['id']
            listing_url = listing['url'] or listing['link']
            listing_title = listing['title']
            
            # Skip listings without a URL
            if not listing_url:
                continue
                
            try:
                if log_callback:
                    log_callback(f"[Craigslist] Checking if listing has been deleted: {listing_title}")
                
                # Access the listing page
                driver.get(listing_url)
                time.sleep(random.uniform(1, 2))  # Short wait to avoid rate limiting
                
                # Check if the listing has been deleted
                html = driver.page_source
                soup = BeautifulSoup(html, 'html.parser')
                
                # Check for common deletion indicators
                deleted = False
                reasons = []
                
                # Check for "deleted by author" text
                deleted_text = soup.find(string=lambda text: text and "deleted by its author" in text)
                if deleted_text:
                    deleted = True
                    reasons.append("Deleted by author")
                
                # Check for "removed" class
                removed_elem = soup.select_one('.removed') or soup.select_one('[class*="removed"]')
                if removed_elem:
                    deleted = True
                    reasons.append("Listing removed")
                
                # Check for "This posting has expired" text
                expired_text = soup.find(string=lambda text: text and "posting has expired" in text)
                if expired_text:
                    deleted = True
                    reasons.append("Posting expired")
                
                # If the listing is deleted, move it to the recently_removed table
                if deleted:
                    reason = ", ".join(reasons)
                    if log_callback:
                        log_callback(f"[Craigslist] Listing deleted: {listing_title}, Reason: {reason}")
                    
                    # Insert into recently_removed table
                    cursor.execute('''
                    INSERT INTO recently_removed 
                    (original_id, title, price, address, source, url, link, neighborhood, reason, image_url, post_date, listing_age)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        listing_id,
                        listing_title,
                        listing['price'],
                        listing['address'],
                        'Craigslist',
                        listing_url,
                        listing_url,
                        listing['neighborhood'],
                        reason,
                        listing['image_url'] if 'image_url' in listing else '',
                        listing['post_date'] if 'post_date' in listing else '',
                        listing['listing_age'] if 'listing_age' in listing else ''
                    ))
                    
                    # Delete from main listings table
                    cursor.execute("DELETE FROM listings WHERE id = ?", (listing_id,))
                    conn.commit()
                    
                    removed_count += 1
                
                checked_count += 1
                
            except Exception as e:
                if log_callback:
                    log_callback(f"[Craigslist] Error checking if listing is deleted: {listing_title}, Error: {str(e)}")
    
    except Exception as e:
        if log_callback:
            log_callback(f"[Craigslist] Error during deleted listings check: {str(e)}")
    finally:
        if driver:
            driver.quit()
    
    if log_callback:
        log_callback(f"[Craigslist] Finished checking for deleted listings. Checked: {checked_count}, Removed: {removed_count}")
    
    return removed_count

def scrape_craigslist(db_conn, thread_id=1, log_callback=None, progress_callback=None):
    """Scrape Craigslist listings and save them to the database."""
    # We'll now use shared_state.scraping_active instead of the global variable
    
    if log_callback:
        log_callback(f"[Craigslist] Thread {thread_id} starting")
    
    # First, check for deleted listings
    removed_count = check_deleted_listings(db_conn, log_callback)
    if log_callback and removed_count > 0:
        log_callback(f"[Craigslist] Removed {removed_count} deleted listings")
    
    # Get parameters from settings table
    cursor = db_conn.cursor()
    
    # Get default location coordinates for San Francisco
    lat = "37.7757"
    lon = "-122.4347"
    
    try:
        # Get parameters from settings
        cursor.execute("SELECT value FROM settings WHERE name = 'max_price'")
        max_price = cursor.fetchone()[0]
        
        cursor.execute("SELECT value FROM settings WHERE name = 'min_bedrooms'")
        min_bedrooms = cursor.fetchone()[0]
        
        cursor.execute("SELECT value FROM settings WHERE name = 'min_sqft'")
        min_sqft = cursor.fetchone()[0]
        
        cursor.execute("SELECT value FROM settings WHERE name = 'search_distance'")
        search_distance = cursor.fetchone()[0]
    except:
        # Use defaults if settings not found
        max_price = "3800"
        min_bedrooms = "1"
        min_sqft = "750"
        search_distance = "0.5"
        
    # Build Craigslist URL with parameters
    url = (f"https://sfbay.craigslist.org/search/san-francisco-ca/apa?lat={lat}&lon={lon}"
           f"&max_price={max_price}&minSqft={min_sqft}&min_bedrooms={min_bedrooms}"
           f"&search_distance={search_distance}")
    
    if log_callback:
        log_callback(f"[Craigslist] Using URL with parameters: max_price={max_price}, min_bedrooms={min_bedrooms}, min_sqft={min_sqft}, search_distance={search_distance}")
        log_callback(f"[Craigslist] Full URL: {url}")
    
    # Initialize counters
    new_listings_count = 0
    total_listings_processed = 0
    
    # Initialize the Chrome driver
    driver = setup_chrome_driver()
    
    try:
        # Get the search results page
        if log_callback:
            log_callback("[Craigslist] Accessing search page...")
        driver.get(url)
        
        # Random wait between 4-7 seconds to look more human
        time.sleep(random.uniform(4, 7))
        
        # Print the page title for debugging
        if log_callback:
            log_callback(f"[Craigslist] Page title: {driver.title}")
        
        # Parse with BeautifulSoup
        soup = BeautifulSoup(driver.page_source, 'html.parser')
        
        # Try different selectors that Craigslist might be using
        listings = soup.find_all('li', class_='result-row') or \
                  soup.select('.gallery-card') or \
                  soup.select('.cl-search-result') or \
                  soup.select('.posting')
        
        total_listings = len(listings)
        if log_callback:
            log_callback(f"[Craigslist] Found {total_listings} listings to process.")
        
        # Current date for new listings
        current_date = datetime.now().strftime('%Y-%m-%d')
        
        for idx, listing in enumerate(listings, start=1):
            # Check if scraping should stop
            if not shared_state.scraping_active:
                if log_callback:
                    log_callback("[Craigslist] Received stop signal, terminating gracefully...")
                break
                
            try:
                # Try different ways to find the title and link
                title_tag = (listing.find('a', class_='result-title') or
                            listing.find('a', class_='posting-title') or
                            listing.find('a', class_='gallery-card-link') or
                            listing.select_one('h3 a'))
                
                title = title_tag.text.strip() if title_tag else ''
                link = title_tag['href'].strip() if title_tag else ''
                
                # Try different ways to find the price
                price_tag = (listing.find('span', class_='result-price') or
                            listing.find('span', class_='price') or
                            listing.select_one('.price'))
                price = price_tag.text.strip() if price_tag else ''
                
                # Clean price format - remove any non-price characters
                if price:
                    price = re.sub(r'[^\d$,.]+', '', price)
                
                # Try different ways to find the neighborhood
                hood_tag = (listing.find('span', class_='result-hood') or
                           listing.find('span', class_='neighborhood') or
                           listing.select_one('.neighborhood'))
                neighborhood = hood_tag.text.strip(" ()") if hood_tag else ''
                
                # Initialize address variable
                address = ''
                
                if link:
                    try:
                        # Check if scraping should stop before visiting detail page
                        if not shared_state.scraping_active:
                            if log_callback:
                                log_callback("[Craigslist] Received stop signal, terminating gracefully...")
                            break
                            
                        # Navigate to the detail page
                        if log_callback:
                            log_callback(f"[Craigslist] Accessing listing details at: {link}")
                        driver.get(link)
                        # Random wait between 2-4 seconds
                        time.sleep(random.uniform(2, 4))
                        
                        detail_soup = BeautifulSoup(driver.page_source, 'html.parser')
                        
                        # Try different ways to find the address
                        address_elem = (detail_soup.find(class_='address-info') or
                                       detail_soup.find(class_='mapaddress') or
                                       detail_soup.select_one('[class*="address"]'))
                        if address_elem:
                            address = address_elem.get_text(strip=True)
                            
                        # If price is still empty, try to get it from the detail page
                        if not price:
                            detail_price = detail_soup.select_one('.price') or detail_soup.select_one('[class*="price"]')
                            if detail_price:
                                price = detail_price.get_text(strip=True)
                                # Clean price format
                                price = re.sub(r'[^\d$,.]+', '', price)
                                
                        # Try to extract first image URL
                        img_elem = (detail_soup.select_one('.gallery img') or
                                   detail_soup.select_one('img.gallery') or
                                   detail_soup.select_one('.gallery-image img') or
                                   detail_soup.select_one('.swipe img') or
                                   detail_soup.find('img', class_='slide') or
                                   detail_soup.select_one('picture img'))
                        image_url = img_elem['src'] if img_elem and 'src' in img_elem.attrs else ''
                        
                        # Extract bedroom and bathroom information
                        beds = ""
                        baths = ""
                        
                        # Check for structured bed/bath/sqft data on Craigslist
                        housing_div = (
                            detail_soup.select_one('.housing') or
                            detail_soup.select_one('.attrgroup') or
                            detail_soup.select_one('.shared-line-bubble')
                        )
                        
                        if housing_div:
                            housing_text = housing_div.get_text(strip=True)
                            
                            # Extract bedrooms using regex
                            bed_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:br|bed|bedroom|bedrooms)', housing_text, re.IGNORECASE)
                            if bed_match:
                                beds = bed_match.group(1)
                            
                            # Extract bathrooms using regex
                            bath_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:ba|bath|bathroom|bathrooms)', housing_text, re.IGNORECASE)
                            if bath_match:
                                baths = bath_match.group(1)
                        
                        # If we didn't find bed/bath info, look in the entire page content
                        if not beds or not baths:
                            # Get all the text from the page
                            page_text = detail_soup.get_text()
                            
                            if not beds:
                                bed_match = re.search(r'(\d+)\s*(?:br|bed|bedroom|bedrooms)', page_text, re.IGNORECASE)
                                if bed_match:
                                    beds = bed_match.group(1)
                            
                            if not baths:
                                bath_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:ba|bath|bathroom|bathrooms)', page_text, re.IGNORECASE)
                                if bath_match:
                                    baths = bath_match.group(1)
                        
                        # Try to extract post date
                        post_date = ''
                        listing_age = ''
                        
                        # Look for the posting date info which usually appears as "posted: X days/hours ago" or in ISO date format
                        post_date_elem = (detail_soup.select_one('.postinginfo time') or 
                                         detail_soup.select_one('.date') or 
                                         detail_soup.select_one('[datetime]'))
                        
                        if post_date_elem:
                            # If there's a datetime attribute, use it
                            if 'datetime' in post_date_elem.attrs:
                                post_date = post_date_elem['datetime']
                            # Otherwise use the text content
                            else:
                                post_date = post_date_elem.get_text(strip=True)
                        
                        # Try to find text that indicates posting age like "posted: 3 days ago"
                        if not post_date:
                            post_text = detail_soup.find(string=lambda text: text and 'posted:' in text.lower())
                            if post_text:
                                post_date = post_text.strip()
                        
                        # Extract listing age if available
                        if post_date:
                            # Extract days/hours ago pattern
                            age_match = re.search(r'(\d+)\s*(day|days|hour|hours|minute|minutes|week|weeks|month|months)\s*ago', post_date, re.IGNORECASE)
                            if age_match:
                                value = int(age_match.group(1))
                                unit = age_match.group(2).lower()
                                if 'day' in unit:
                                    listing_age = f"{value} days"
                                elif 'hour' in unit:
                                    listing_age = f"{value} hours"
                                elif 'minute' in unit:
                                    listing_age = f"< 1 day"
                                elif 'week' in unit:
                                    listing_age = f"{value * 7} days"
                                elif 'month' in unit:
                                    listing_age = f"{value * 30} days"
                    except Exception as e:
                        if log_callback:
                            log_callback(f"[Craigslist] Error processing detail page for {link}: {e}")
                
                # Extract unit number from title or address
                unit = extract_unit_number(title) or extract_unit_number(address)
                
                # Create the new listing data
                new_listing = {
                    'Title': title,
                    'Price': price,
                    'Neighborhood': neighborhood,
                    'Link': link,
                    'Address': address,
                    'Unit': unit,
                    'First_Seen': current_date,
                    'Source': 'Craigslist',
                    'Image_Url': image_url if 'image_url' in locals() else '',
                    'Post_Date': post_date if 'post_date' in locals() and post_date else '',
                    'Listing_Age': listing_age if 'listing_age' in locals() and listing_age else '',
                    'Bedrooms': beds if 'beds' in locals() and beds else None,
                    'Bathrooms': baths if 'baths' in locals() and baths else None
                }
                
                # Try to save the listing
                if save_listing(db_conn, new_listing, log_callback):
                    new_listings_count += 1
                
                total_listings_processed += 1
                if log_callback:
                    log_callback(f"[Craigslist] Processed {total_listings_processed}/{total_listings} listings")
                
                # Send progress update
                if progress_callback:
                    progress_callback(total_listings, total_listings_processed, new_listings_count)
                    
            except Exception as e:
                if log_callback:
                    log_callback(f"[Craigslist] Error processing listing {idx}: {e}")
                
        if log_callback:
            if not shared_state.scraping_active:
                log_callback(f"[Craigslist] Scraping stopped by user after processing {total_listings_processed}/{total_listings} listings.")
            else:
                log_callback(f"[Craigslist] Scraping completed!")
                log_callback(f"[Craigslist] Total listings processed: {total_listings_processed}")
                log_callback(f"[Craigslist] New listings added: {new_listings_count}")
        
    except Exception as e:
        if log_callback:
            log_callback(f"[Craigslist] Scraper error: {e}")
    finally:
        # Make sure to close the browser
        driver.quit()
        if log_callback:
            log_callback(f"[Craigslist] Thread {thread_id} completed")
        
        # Send final progress update
        if progress_callback:
            progress_callback(total_listings, total_listings_processed, new_listings_count)

def scrape_apartments_com(db_conn, thread_id=2, log_callback=None, progress_callback=None):
    """Scrape Apartments.com listings and save them to the database."""
    # We'll now use shared_state.scraping_active instead of the global variable
    
    if log_callback:
        log_callback(f"[Apartments.com] Thread {thread_id} starting")
    
    # URL for Apartments.com search
    url = "https://www.apartments.com/?sk=9a31e5717041635a4851d0da9d196159&bb=8o822ok-yOikngQ"
    
    # Initialize counters
    new_listings_count = 0
    total_listings_processed = 0
    
    # Initialize the Chrome driver
    driver = setup_chrome_driver()
    
    try:
        # Get the search results page
        if log_callback:
            log_callback("[Apartments.com] Accessing search page...")
        driver.get(url)
        
        # Random wait to let the page fully load (apartments.com has more JS)
        time.sleep(random.uniform(5, 10))
        
        # Check if scraping should stop
        if not shared_state.scraping_active:
            if log_callback:
                log_callback("[Apartments.com] Received stop signal, terminating gracefully...")
            return
        
        # Print the page title for debugging
        if log_callback:
            log_callback(f"[Apartments.com] Page title: {driver.title}")
        
        # Parse with BeautifulSoup
        soup = BeautifulSoup(driver.page_source, 'html.parser')
        
        # Find all property listings
        # Apartments.com typically uses .property-info, placard, or similar classes
        listings = soup.select('.property-info') or \
                  soup.select('article.placard') or \
                  soup.select('li.mortar-wrapper') or \
                  soup.select('[data-url*="apartments.com/"]')
        
        total_listings = len(listings)
        if log_callback:
            log_callback(f"[Apartments.com] Found {total_listings} listings to process.")
        
        # Current date for new listings
        current_date = datetime.now().strftime('%Y-%m-%d')
        
        for idx, listing in enumerate(listings, start=1):
            # Check if scraping should stop
            if not shared_state.scraping_active:
                if log_callback:
                    log_callback("[Apartments.com] Received stop signal, terminating gracefully...")
                break
                
            try:
                # Extract title
                title_tag = (listing.select_one('a.property-link') or 
                            listing.select_one('a.property-title') or
                            listing.select_one('.property-title') or 
                            listing.select_one('.property-link') or
                            listing.select_one('span.js-placardTitle'))
                
                title = title_tag.text.strip() if title_tag else ''
                
                # Extract link
                link_tag = (listing.select_one('a.property-link') or
                           listing.select_one('a.property-title') or
                           listing.select_one('a[href*="apartments.com/"]'))
                
                link = link_tag['href'] if link_tag and 'href' in link_tag.attrs else ''
                
                # Extract price
                price_tag = (listing.select_one('.property-pricing') or
                            listing.select_one('.price-range') or
                            listing.select_one('span.price'))
                
                price = price_tag.text.strip() if price_tag else ''
                
                # Clean price format - remove any non-price characters
                if price:
                    price = re.sub(r'[^\d$,.]+', '', price)
                
                # Extract address
                address_tag = (listing.select_one('.property-address') or
                              listing.select_one('.location') or
                              listing.select_one('.propertyAddress') or
                              listing.select_one('.property-address'))
                
                address = address_tag.text.strip() if address_tag else ''
                
                # Extract neighborhood if available
                hood_tag = (listing.select_one('.neighborhood') or
                           listing.select_one('.submarket') or
                           listing.select_one('.property-neighborhood'))
                
                neighborhood = hood_tag.text.strip() if hood_tag else ''
                
                # Get more details if there's a valid link
                detail_address = address
                if link:
                    try:
                        # Check if scraping should stop before visiting detail page
                        if not shared_state.scraping_active:
                            if log_callback:
                                log_callback("[Apartments.com] Received stop signal, terminating gracefully...")
                            break
                            
                        if log_callback:
                            log_callback(f"[Apartments.com] Accessing listing details at: {link}")
                        driver.get(link)
                        time.sleep(random.uniform(3, 5))  # Apartments.com needs more time to load
                        
                        detail_soup = BeautifulSoup(driver.page_source, 'html.parser')
                        
                        # Try to get more detailed address
                        detail_address_tag = (detail_soup.select_one('.propertyAddressContainer') or
                                            detail_soup.select_one('.propertyAddress') or
                                            detail_soup.select_one('[itemprop="address"]'))
                        
                        if detail_address_tag:
                            detail_address = detail_address_tag.text.strip()
                            
                        # If title is empty, try to get it from the details page
                        if not title:
                            detail_title_tag = detail_soup.select_one('h1.propertyName')
                            if detail_title_tag:
                                title = detail_title_tag.text.strip()
                                
                        # If price is still empty, try to get it from the detail page
                        if not price:
                            detail_price = detail_soup.select_one('.rentInfoDetail') or detail_soup.select_one('.pricingSection') or detail_soup.select_one('[class*="price"]')
                            if detail_price:
                                price = detail_price.get_text(strip=True)
                                # Clean price format
                                price = re.sub(r'[^\d$,.]+', '', price)
                        
                        # Try to extract first image URL
                        img_elem = (detail_soup.select_one('.swiper-slide img') or 
                                    detail_soup.select_one('.carouselInner img') or
                                    detail_soup.select_one('.propertyImage img') or
                                    detail_soup.select_one('img.mainImage') or
                                    detail_soup.select_one('.imageContainer img'))
                        image_url = img_elem['src'] if img_elem and 'src' in img_elem.attrs else ''
                        
                        # Try to extract post date and listing age
                        post_date = ''
                        listing_age = ''
                        
                        # Apartments.com often shows "Listed X days ago" or "Updated X days ago"
                        listing_date_elem = (detail_soup.select_one('.lastUpdated') or 
                                           detail_soup.select_one('.datePosted') or
                                           detail_soup.select_one('[data-tid="last-updated"]') or
                                           detail_soup.find(string=lambda text: text and ('listed' in text.lower() or 'updated' in text.lower())))
                        
                        if listing_date_elem:
                            if hasattr(listing_date_elem, 'get_text'):
                                post_date = listing_date_elem.get_text(strip=True)
                            else:
                                post_date = str(listing_date_elem).strip()
                        
                        # Extract listing age if available
                        if post_date:
                            # Extract days/hours ago pattern
                            age_match = re.search(r'(?:listed|updated)?\s*(\d+)\s*(day|days|hour|hours|minute|minutes|week|weeks|month|months)(?:\s*ago)?', 
                                                post_date, re.IGNORECASE)
                            if age_match:
                                value = int(age_match.group(1))
                                unit = age_match.group(2).lower()
                                if 'day' in unit:
                                    listing_age = f"{value} days"
                                elif 'hour' in unit:
                                    listing_age = f"{value} hours"
                                elif 'minute' in unit:
                                    listing_age = f"< 1 day"
                                elif 'week' in unit:
                                    listing_age = f"{value * 7} days"
                                elif 'month' in unit:
                                    listing_age = f"{value * 30} days"
                        
                        # Extract bedroom and bathroom information
                        beds = ""
                        baths = ""
                        sqft = ""
                        
                        # Look for dedicated bed/bath/sqft sections first
                        beds_elem = detail_soup.select_one('[data-tid="bed-info"]') or \
                                  detail_soup.select_one('.beds') or \
                                  detail_soup.select_one('.rentDetailOptionName:contains("Beds")')
                                  
                        baths_elem = detail_soup.select_one('[data-tid="bath-info"]') or \
                                   detail_soup.select_one('.baths') or \
                                   detail_soup.select_one('.rentDetailOptionName:contains("Baths")')
                                   
                        sqft_elem = detail_soup.select_one('[data-tid="sqft-info"]') or \
                                  detail_soup.select_one('.sqft') or \
                                  detail_soup.select_one('.rentDetailOptionName:contains("Sq Ft")')
                        
                        # Extract beds if found in dedicated element
                        if beds_elem:
                            beds_text = beds_elem.get_text(strip=True)
                            bed_match = re.search(r'(\d+(?:\.\d+)?)', beds_text)
                            if bed_match:
                                beds = bed_match.group(1)
                        
                        # Extract baths if found in dedicated element
                        if baths_elem:
                            baths_text = baths_elem.get_text(strip=True)
                            bath_match = re.search(r'(\d+(?:\.\d+)?)', baths_text)
                            if bath_match:
                                baths = bath_match.group(1)
                        
                        # Extract sqft if found in dedicated element
                        if sqft_elem:
                            sqft_text = sqft_elem.get_text(strip=True)
                            sqft_match = re.search(r'(\d+(?:,\d+)?)', sqft_text)
                            if sqft_match:
                                sqft = sqft_match.group(1)
                        
                        # If we couldn't find dedicated elements, try with combined elements
                        if not beds or not baths:
                            # Try to find combined bed/bath info
                            bed_bath_elem = (
                                detail_soup.select_one('.rentRollup') or
                                detail_soup.select_one('.specList') or
                                detail_soup.select_one('.priceBedRangeInfo') or
                                detail_soup.select_one('.propertyFeatures') or
                                detail_soup.select_one('.unitDetailsText')
                            )
                            
                            if bed_bath_elem:
                                bed_bath_text = bed_bath_elem.get_text(strip=True)
                                
                                # Only extract bedrooms if we don't already have it
                                if not beds:
                                    # Make sure we match "X bed" or similar patterns
                                    bed_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:bed|bd|br)', bed_bath_text, re.IGNORECASE)
                                    if bed_match:
                                        beds = bed_match.group(1)
                                
                                # Only extract bathrooms if we don't already have it
                                if not baths:
                                    # Make sure we match "X bath" or similar patterns
                                    bath_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:bath|ba)', bed_bath_text, re.IGNORECASE)
                                    if bath_match:
                                        baths = bath_match.group(1)
                        
                        # Try alternative selectors if we still don't have values
                        if not beds:
                            # Try looking for text containing bedrooms in the page
                            for element in detail_soup.select('div, span, p'):
                                text = element.get_text(strip=True)
                                if re.search(r'\b(?:bedroom|bed|bd)\b', text, re.IGNORECASE) and not re.search(r'\b(?:bath|bathroom|ba)\b', text, re.IGNORECASE):
                                    bed_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:bed|bd|br|bedroom)', text, re.IGNORECASE)
                                    if bed_match:
                                        beds = bed_match.group(1)
                                        break
                        
                        if not baths:
                            # Try looking for text containing bathrooms in the page
                            for element in detail_soup.select('div, span, p'):
                                text = element.get_text(strip=True)
                                if re.search(r'\b(?:bathroom|bath|ba)\b', text, re.IGNORECASE) and not re.search(r'\b(?:bed|bedroom|bd)\b', text, re.IGNORECASE):
                                    bath_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:bath|ba|bathroom)', text, re.IGNORECASE)
                                    if bath_match:
                                        baths = bath_match.group(1)
                                        break
                        
                        # Make sure beds is not a very large number (which might be sqft)
                        if beds and float(beds) > 10:  # Most apartments don't have more than 10 bedrooms
                            if log_callback:
                                log_callback(f"[Apartments.com] Suspicious bedroom value: {beds} for {link}. Setting to empty.")
                            beds = ""
                        
                        # Log extracted values for debugging
                        if log_callback:
                            log_callback(f"[Apartments.com] Extracted values for {title}: beds={beds}, baths={baths}")
                                
                    except Exception as e:
                        if log_callback:
                            log_callback(f"[Apartments.com] Error processing detail page for {link}: {e}")
                
                # Extract unit number from title or address
                unit = extract_unit_number(title) or extract_unit_number(detail_address)
                
                # Create the new listing data
                new_listing = {
                    'Title': title,
                    'Price': price,
                    'Neighborhood': neighborhood,
                    'Link': link,
                    'Address': detail_address,
                    'Unit': unit,
                    'First_Seen': current_date,
                    'Source': 'Apartments.com',
                    'Image_Url': image_url if 'image_url' in locals() else '',
                    'Post_Date': post_date if 'post_date' in locals() and post_date else '',
                    'Listing_Age': listing_age if 'listing_age' in locals() and listing_age else '',
                    'Bedrooms': beds if 'beds' in locals() and beds else None,
                    'Bathrooms': baths if 'baths' in locals() and baths else None
                }
                
                # Try to save the listing
                if save_listing(db_conn, new_listing, log_callback):
                    new_listings_count += 1
                
                total_listings_processed += 1
                if log_callback:
                    log_callback(f"[Apartments.com] Processed {total_listings_processed}/{total_listings} listings")
                
                # Send progress update
                if progress_callback:
                    progress_callback(total_listings, total_listings_processed, new_listings_count)
                    
            except Exception as e:
                if log_callback:
                    log_callback(f"[Apartments.com] Error processing listing {idx}: {e}")
        
        if log_callback:
            if not shared_state.scraping_active:
                log_callback(f"[Apartments.com] Scraping stopped by user after processing {total_listings_processed}/{total_listings} listings.")
            else:
                log_callback(f"[Apartments.com] Scraping completed!")
                log_callback(f"[Apartments.com] Total listings processed: {total_listings_processed}")
                log_callback(f"[Apartments.com] New listings added: {new_listings_count}")
        
    except Exception as e:
        if log_callback:
            log_callback(f"[Apartments.com] Scraper error: {e}")
    finally:
        # Make sure to close the browser
        driver.quit()
        if log_callback:
            log_callback(f"[Apartments.com] Thread {thread_id} completed")
        
        # Send final progress update
        if progress_callback:
            progress_callback(total_listings, total_listings_processed, new_listings_count)

def scrape_zillow(db_conn, thread_id=3, log_callback=None, progress_callback=None):
    """Scrape Zillow listings and save them to the database."""
    # We'll now use shared_state.scraping_active instead of the global variable
    
    if log_callback:
        log_callback(f"[Zillow] Thread {thread_id} starting")
    
    # Get URL parameters from settings
    cursor = db_conn.cursor()
    
    # Get base map coordinates
    west = -122.44736258177745
    east = -122.4199396768092
    south = 37.767233215059505
    north = 37.785719925828026
    
    # Get settings values or use defaults
    try:
        cursor.execute("SELECT value FROM settings WHERE name = 'max_price'")
        max_price = cursor.fetchone()[0]
        
        cursor.execute("SELECT value FROM settings WHERE name = 'min_bedrooms'")
        min_bedrooms = cursor.fetchone()[0]
        
        cursor.execute("SELECT value FROM settings WHERE name = 'min_sqft'")
        min_sqft = cursor.fetchone()[0]
    except:
        # Use defaults if settings not found
        max_price = "3800"
        min_bedrooms = "1"
        min_sqft = "750"
    
    # Convert to integers and calculate monthly payment (mp) as a rough estimate
    max_price_int = int(max_price)
    max_monthly = max_price_int  # For rentals, these are the same
    
    # Build the Zillow URL with parameters
    url = (f"https://www.zillow.com/homes/for_rent/?searchQueryState=%7B%22pagination%22%3A%7B%7D%2C%22isMapVisible%22%3Atrue%2C"
           f"%22mapBounds%22%3A%7B%22west%22%3A{west}%2C%22east%22%3A{east}%2C%22south%22%3A{south}%2C%22north%22%3A{north}%7D%2C"
           f"%22mapZoom%22%3A15%2C%22customRegionId%22%3A%22d5d5767fdbX1-CR19ak9xqv1zoha_179s82%22%2C"
           f"%22filterState%22%3A%7B%22sort%22%3A%7B%22value%22%3A%22days%22%7D%2C%22fr%22%3A%7B%22value%22%3Atrue%7D%2C"
           f"%22fsba%22%3A%7B%22value%22%3Afalse%7D%2C%22fsbo%22%3A%7B%22value%22%3Afalse%7D%2C%22nc%22%3A%7B%22value%22%3Afalse%7D%2C"
           f"%22cmsn%22%3A%7B%22value%22%3Afalse%7D%2C%22auc%22%3A%7B%22value%22%3Afalse%7D%2C%22fore%22%3A%7B%22value%22%3Afalse%7D%2C"
           f"%22price%22%3A%7B%22min%22%3A0%2C%22max%22%3A{max_price_int}%7D%2C%22mp%22%3A%7B%22min%22%3A0%2C%22max%22%3A{max_monthly}%7D%2C"
           f"%22beds%22%3A%7B%22min%22%3A{min_bedrooms}%7D%2C%22baths%22%3A%7B%22min%22%3A1%7D%2C%22sqft%22%3A%7B%22min%22%3A{min_sqft}%7D%7D%2C"
           f"%22isListVisible%22%3Atrue%2C%22usersSearchTerm%22%3A%22%22%7D")
    
    if log_callback:
        log_callback(f"[Zillow] Using URL with parameters: max_price={max_price}, min_bedrooms={min_bedrooms}, min_sqft={min_sqft}")
    
    # Initialize counters
    new_listings_count = 0
    total_listings_processed = 0
    
    # Initialize the Chrome driver
    driver = setup_chrome_driver()
    
    try:
        # Get the search results page
        if log_callback:
            log_callback("[Zillow] Accessing search page...")
        driver.get(url)
        
        # Wait longer for Zillow as it has heavy JS loading
        time.sleep(random.uniform(8, 12))
        
        # Check if scraping should stop
        if not shared_state.scraping_active:
            if log_callback:
                log_callback("[Zillow] Received stop signal, terminating gracefully...")
            return
        
        # Print the page title for debugging
        if log_callback:
            log_callback(f"[Zillow] Page title: {driver.title}")
        
        # Scroll down to load more listings (Zillow uses infinite scroll)
        for _ in range(3):  # Scroll a few times to load more listings
            # Check if scraping should stop
            if not shared_state.scraping_active:
                if log_callback:
                    log_callback("[Zillow] Received stop signal, terminating gracefully...")
                return
                
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            time.sleep(random.uniform(3, 5))
        
        # Parse with BeautifulSoup
        soup = BeautifulSoup(driver.page_source, 'html.parser')
        
        # Try to find listing data from script tags (Zillow often stores data in JS variables)
        listings_data = []
        try:
            # Look for listing data in script tags
            script_tags = soup.find_all('script', type='application/json')
            for script in script_tags:
                # Check if scraping should stop
                if not shared_state.scraping_active:
                    if log_callback:
                        log_callback("[Zillow] Received stop signal, terminating gracefully...")
                    return
                    
                try:
                    data = json.loads(script.string)
                    # Look for property listing data in the JSON
                    if isinstance(data, dict) and 'cat1' in str(data) or 'searchResults' in str(data):
                        # Extract the search results if they exist
                        if 'searchResults' in data:
                            if 'listResults' in data['searchResults']:
                                listings_data = data['searchResults']['listResults']
                                if log_callback:
                                    log_callback(f"[Zillow] Found {len(listings_data)} listings in script tag data")
                                break
                except (json.JSONDecodeError, AttributeError) as e:
                    continue
        except Exception as e:
            if log_callback:
                log_callback(f"[Zillow] Error extracting JSON data: {e}")
        
        # If we couldn't find listings in script tags, try CSS selectors
        if not listings_data:
            # Look for property cards using various potential selectors
            property_cards = soup.select('article[data-test="property-card"]') or \
                            soup.select('div[data-test="property-card"]') or \
                            soup.select('li[data-test="search-result"]') or \
                            soup.select('div.list-card')
            
            if property_cards:
                if log_callback:
                    log_callback(f"[Zillow] Found {len(property_cards)} property cards using CSS selectors")
                
                # Process property cards from HTML
                current_date = datetime.now().strftime('%Y-%m-%d')
                
                for idx, card in enumerate(property_cards, start=1):
                    # Check if scraping should stop
                    if not shared_state.scraping_active:
                        if log_callback:
                            log_callback("[Zillow] Received stop signal, terminating gracefully...")
                        break
                        
                    try:
                        # Extract details from the card
                        title_tag = card.select_one('a.property-card-link') or \
                                   card.select_one('a[data-test="property-card-link"]') or \
                                   card.select_one('a[data-test="address"]')
                        
                        title = ""
                        link = ""
                        if title_tag:
                            title = title_tag.text.strip()
                            link = title_tag.get('href', '')
                            # Make sure link is absolute
                            if link and not link.startswith('http'):
                                link = f"https://www.zillow.com{link}"
                        
                        # Extract price
                        price_tag = card.select_one('span[data-test="property-card-price"]') or \
                                   card.select_one('.StyledPriceLine') or \
                                   card.select_one('.PropertyCardWrapper__StyledPriceLine') or \
                                   card.select_one('.homePriceV2') or \
                                   card.select_one('.homePrice') or \
                                   card.select_one('.price') or \
                                   card.select_one('span[data-rf-test-id="home-card-price"]')
                        
                        price = price_tag.text.strip() if price_tag else ''
                        
                        # Clean the price (remove extra text, keep only the price)
                        if price:
                            # First try to match the format "$X,XXX/mo"
                            price_match = re.search(r'\$(\d{1,3}(?:,\d{3})*(?:\.\d+)?)', price)
                            if price_match:
                                price = '$' + price_match.group(1)
                            else:
                                # Fallback to just keeping digits, dollar signs and commas
                                price = re.sub(r'[^\d$,.]+', '', price)
                        
                        if log_callback and price:
                            log_callback(f"[Zillow] Extracted price: {price} from card {idx}")
                        
                        # Extract address
                        address_tag = card.select_one('address') or \
                                     card.select_one('[data-test="property-card-addr"]') or \
                                     card.select_one('.list-card-addr')
                        
                        address = address_tag.text.strip() if address_tag else title  # Use title as fallback
                        
                        # Extract beds/baths/sqft
                        details_tag = card.select_one('.HomeStatsV2') or \
                                    card.select_one('.HomeStats') or \
                                    card.select_one('.stats') or \
                                    card.select('.statsValue')
                        
                        beds = baths = sqft = ""
                        
                        # First try to find the newer structure with ul/li elements (from example)
                        home_details_list = card.select_one('ul[class*="StyledPropertyCardHomeDetailsList"]') or \
                                          card.select_one('ul.dFYPvN') or \
                                          card.select_one('ul.HomeDetailsList')
                        
                        if home_details_list:
                            # Go through the list items
                            list_items = home_details_list.select('li')
                            for item in list_items:
                                item_text = item.get_text(strip=True)
                                if 'bd' in item_text or 'bed' in item_text:
                                    # Extract just the number
                                    bed_match = re.search(r'(\d+(?:\.\d+)?)', item_text)
                                    if bed_match:
                                        beds = bed_match.group(1)
                                elif 'ba' in item_text or 'bath' in item_text:
                                    # Extract just the number
                                    bath_match = re.search(r'(\d+(?:\.\d+)?)', item_text)
                                    if bath_match:
                                        baths = bath_match.group(1)
                                elif 'sqft' in item_text:
                                    # Extract just the number
                                    sqft_match = re.search(r'(\d+(?:,\d+)?)', item_text)
                                    if sqft_match:
                                        sqft = sqft_match.group(1)
                        
                        # If we didn't find details with the new structure, try the older methods
                        elif details_tag:
                            # If we got multiple elements, process each one
                            if isinstance(details_tag, list):
                                details_text = " ".join([d.text.strip() for d in details_tag])
                            else:
                                details_text = details_tag.text.strip()
                            
                            # Extract beds, baths, sqft using regex
                            beds_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:bed|bd)', details_text, re.IGNORECASE)
                            baths_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:bath|ba)', details_text, re.IGNORECASE)
                            sqft_match = re.search(r'(\d+(?:,\d+)?)\s*(?:sq\s*ft|sqft)', details_text, re.IGNORECASE)
                            
                            beds = beds_match.group(1) if beds_match else ""
                            baths = baths_match.group(1) if baths_match else ""
                            sqft = sqft_match.group(1) if sqft_match else ""
                        else:
                            # Try individual selectors for stats
                            beds_tag = card.select_one('[data-rf-test-id="home-card-beds"]') or \
                                      card.select_one('.beds') or \
                                      card.select_one('li b:contains("bd")')
                            baths_tag = card.select_one('[data-rf-test-id="home-card-baths"]') or \
                                       card.select_one('.baths') or \
                                       card.select_one('li b:contains("ba")')
                            sqft_tag = card.select_one('[data-rf-test-id="home-card-sqft"]') or \
                                      card.select_one('.sqft')
                            
                            beds = beds_tag.text.strip() if beds_tag else ""
                            baths = baths_tag.text.strip() if baths_tag else ""
                            sqft = sqft_tag.text.strip() if sqft_tag else ""
                        
                        # Clean up the values if needed
                        if beds:
                            beds_match = re.search(r'(\d+(?:\.\d+)?)', beds)
                            if beds_match:
                                beds = beds_match.group(1)
                                
                        if baths:
                            baths_match = re.search(r'(\d+(?:\.\d+)?)', baths)
                            if baths_match:
                                baths = baths_match.group(1)
                        
                        # Extract image
                        img_tag = card.select_one('img') or card.select_one('[data-test="property-image"]')
                        img_url = img_tag.get('src', '') if img_tag else ''
                        
                        # Extract post date or listing age
                        post_date = ""
                        listing_age = ""
                        date_tag = card.select_one('.ListingAge') or \
                                  card.select_one('.listingAge') or \
                                  card.select_one('[data-rf-test-id="home-card-listing-age"]')
                        
                        if date_tag:
                            listing_age = date_tag.text.strip()
                            # Try to extract just the days if it's in a format like "Listed 3 days ago"
                            days_match = re.search(r'(\d+)\s*day', listing_age, re.IGNORECASE)
                            if days_match:
                                days = int(days_match.group(1))
                                post_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
                        
                        # Construct the listing
                        new_listing = {
                            'Title': title,
                            'Price': price,
                            'Address': address,
                            'Link': link,
                            'Unit': extract_unit_number(title) or extract_unit_number(address),
                            'First_Seen': current_date,
                            'Source': 'Zillow',
                            'Image_Url': img_url,
                            'Bedrooms': beds if beds else None,
                            'Bathrooms': baths if baths else None,
                            'Post_Date': post_date if post_date else '',
                            'Listing_Age': listing_age if listing_age else ''
                        }
                        
                        # Try to save the listing
                        if save_listing(db_conn, new_listing, log_callback):
                            new_listings_count += 1
                        
                        total_listings_processed += 1
                        
                        # Log progress
                        if log_callback and idx % 5 == 0:
                            log_callback(f"[Zillow] Processed {total_listings_processed}/{len(property_cards)} listings")
                        
                        # Send progress update
                        if progress_callback:
                            progress_callback(len(property_cards), total_listings_processed, new_listings_count)
                        
                        # Add a small delay between processing cards
                        time.sleep(random.uniform(0.5, 1.5))
                        
                    except Exception as e:
                        if log_callback:
                            log_callback(f"[Zillow] Error processing card {idx}: {e}")
            else:
                if log_callback:
                    log_callback("[Zillow] Couldn't find property cards using CSS selectors")
        
        # Process listings data from JSON if available
        else:
            current_date = datetime.now().strftime('%Y-%m-%d')
            
            for idx, item in enumerate(listings_data, start=1):
                # Check if scraping should stop
                if not shared_state.scraping_active:
                    if log_callback:
                        log_callback("[Zillow] Received stop signal, terminating gracefully...")
                    break
                    
                try:
                    # Extract data from the JSON structure
                    address = item.get('address', '')
                    price = item.get('price', '')
                    beds = item.get('beds', '')
                    baths = item.get('baths', '')
                    sqft = item.get('area', '')
                    property_id = item.get('id', '')
                    
                    # Construct zillow URL for the listing
                    link = f"https://www.zillow.com/homes/{property_id}_zpid/"
                    if 'detailUrl' in item:
                        link = item['detailUrl']
                        if not link.startswith('http'):
                            link = f"https://www.zillow.com{link}"
                    
                    # Get images if available
                    img_url = ""
                    if 'imgSrc' in item:
                        img_url = item['imgSrc']
                    
                    # Create title from address
                    title = address
                    
                    # Extract listing age or post date from JSON data
                    post_date = ""
                    listing_age = ""
                    
                    # Zillow JSON data often includes 'daysOnZillow' or similarly named field
                    days_on_zillow = item.get('daysOnZillow') or item.get('variableData', {}).get('text', '') or ""
                    listing_date = item.get('listingDateTime') or item.get('datePosted', '')
                    
                    if days_on_zillow:
                        if isinstance(days_on_zillow, int):
                            listing_age = f"{days_on_zillow} days"
                            post_date = f"{days_on_zillow} days on Zillow"
                        elif isinstance(days_on_zillow, str):
                            post_date = days_on_zillow
                            # Try to extract number of days from string
                            age_match = re.search(r'(\d+)\s*(?:day|days)', days_on_zillow, re.IGNORECASE)
                            if age_match:
                                days = int(age_match.group(1))
                                listing_age = f"{days} days"
                    
                    # If we have a listing date but no days, calculate days
                    if listing_date and not listing_age:
                        try:
                            # Handle different date formats
                            if isinstance(listing_date, str):
                                if 'T' in listing_date:  # ISO format
                                    listing_datetime = datetime.fromisoformat(listing_date.replace('Z', '+00:00'))
                                else:
                                    # Try common formats
                                    formats = ['%Y-%m-%d', '%m/%d/%Y', '%b %d, %Y']
                                    for fmt in formats:
                                        try:
                                            listing_datetime = datetime.strptime(listing_date, fmt)
                                            break
                                        except ValueError:
                                            continue
                                    else:
                                        listing_datetime = None
                            else:
                                listing_datetime = None
                                
                            if listing_datetime:
                                # Calculate days between listing date and now
                                days_diff = (datetime.now() - listing_datetime).days
                                listing_age = f"{days_diff} days"
                                if not post_date:
                                    post_date = f"Listed {listing_datetime.strftime('%b %d, %Y')}"
                        except Exception as e:
                            # Silently fail on date parsing errors
                            pass
                    
                    # Construct the listing
                    new_listing = {
                        'Title': title,
                        'Price': price,
                        'Address': address,
                        'Link': link,
                        'Unit': extract_unit_number(title) or extract_unit_number(address),
                        'First_Seen': current_date,
                        'Source': 'Zillow',
                        'Image_Url': img_url,
                        'Bedrooms': beds if beds else None,
                        'Bathrooms': baths if baths else None,
                        'Post_Date': post_date if post_date else '',
                        'Listing_Age': listing_age if listing_age else ''
                    }
                    
                    # Try to save the listing
                    if save_listing(db_conn, new_listing, log_callback):
                        new_listings_count += 1
                    
                    total_listings_processed += 1
                    
                    # Log progress
                    if log_callback and idx % 5 == 0:
                        log_callback(f"[Zillow] Processed {total_listings_processed}/{len(listings_data)} listings")
                    
                except Exception as e:
                    if log_callback:
                        log_callback(f"[Zillow] Error processing JSON listing {idx}: {e}")
        
        if log_callback:
            if not shared_state.scraping_active:
                log_callback(f"[Zillow] Scraping stopped by user after processing {total_listings_processed} listings.")
            else:
                log_callback(f"[Zillow] Scraping completed!")
                log_callback(f"[Zillow] Total listings processed: {total_listings_processed}")
                log_callback(f"[Zillow] New listings added: {new_listings_count}")
        
    except Exception as e:
        if log_callback:
            log_callback(f"[Zillow] Scraper error: {e}")
    finally:
        # Close the browser
        driver.quit()
        if log_callback:
            log_callback(f"[Zillow] Thread {thread_id} completed")
        
        # Send final progress update
        if progress_callback:
            progress_callback(total_listings_processed, total_listings_processed, new_listings_count)

def scrape_redfin(db_conn, thread_id=4, log_callback=None, progress_callback=None):
    """Scrape Redfin listings and save them to the database."""
    # Use shared_state.scraping_active to check if scraping should continue
    
    if log_callback:
        log_callback(f"[Redfin] Thread {thread_id} starting")
    
    # Get URL parameters from settings
    cursor = db_conn.cursor()
    
    # Get settings values or use defaults
    try:
        cursor.execute("SELECT value FROM settings WHERE name = 'max_price'")
        max_price = cursor.fetchone()[0]
        
        cursor.execute("SELECT value FROM settings WHERE name = 'min_bedrooms'")
        min_bedrooms = cursor.fetchone()[0]
        
        cursor.execute("SELECT value FROM settings WHERE name = 'min_bathrooms'")
        min_bathrooms = cursor.fetchone()[0]
        
        cursor.execute("SELECT value FROM settings WHERE name = 'min_sqft'")
        min_sqft = cursor.fetchone()[0]
    except:
        # Use defaults if settings not found
        max_price = "4000"
        min_bedrooms = "1"
        min_bathrooms = "1"
        min_sqft = "600"
    
    # Define viewport coordinates (north, south, east, west)
    north = 37.78349
    south = 37.76846
    east = -122.42394
    west = -122.44493
    
    # Build the Redfin URL with parameters
    # Format max price as "4k" for $4000
    max_price_formatted = f"{int(max_price) // 1000}k" if int(max_price) >= 1000 else max_price
    
    url = (f"https://www.redfin.com/neighborhood/766321/CA/San-Francisco/Alamo-Square-Historic-District/apartments-for-rent/filter/"
           f"max-price={max_price_formatted},min-beds={min_bedrooms},min-baths={min_bathrooms},min-sqft={min_sqft},"
           f"viewport={north}:{south}:{east}:{west},no-outline")
    
    if log_callback:
        log_callback(f"[Redfin] Using URL with parameters: max_price={max_price_formatted}, min_beds={min_bedrooms}, "
                    f"min_baths={min_bathrooms}, min_sqft={min_sqft}")
    
    # Initialize counters
    new_listings_count = 0
    total_listings_processed = 0
    
    # Initialize the Chrome driver
    driver = setup_chrome_driver()
    
    try:
        # Get the search results page
        if log_callback:
            log_callback("[Redfin] Accessing search page...")
        driver.get(url)
        
        # Wait for page to load (Redfin has JS loading)
        time.sleep(random.uniform(8, 12))
        
        # Check if scraping should stop
        if not shared_state.scraping_active:
            if log_callback:
                log_callback("[Redfin] Received stop signal, terminating gracefully...")
            return
        
        # Print the page title for debugging
        if log_callback:
            log_callback(f"[Redfin] Page title: {driver.title}")
        
        # Scroll down to load more listings (Redfin may use infinite scroll)
        for _ in range(3):  # Scroll a few times to load more listings
            # Check if scraping should stop
            if not shared_state.scraping_active:
                if log_callback:
                    log_callback("[Redfin] Received stop signal, terminating gracefully...")
                return
                
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            time.sleep(random.uniform(3, 5))
        
        # Parse with BeautifulSoup
        soup = BeautifulSoup(driver.page_source, 'html.parser')
        
        # Try to find the search results container
        search_results = soup.select('div.HomeCardContainer') or \
                         soup.select('.bp-Homecard') or \
                         soup.select('div[data-rf-test-name="mapHomeCard"]')
        
        # If we couldn't find search results with specific selectors, try more generic ones
        if not search_results:
            search_results = soup.select('div[data-rf-test-id="home-card"]') or \
                            soup.select('a[data-rf-test-id="home-card-link"]') or \
                            soup.select('.MapHomecardWrapper') or \
                            soup.select('.bp-InteractiveHomecard') or \
                            soup.select('.SearchResultItem') or \
                            soup.select('div.HomeCard')
        
        # Debug: Output some of the page HTML to understand the structure
        if log_callback:
            log_callback("[Redfin Debug] Page structure analysis:")
            # Look for potential containers
            containers = soup.select('div.HomeCardContainer') or soup.select('.bp-Homecard') or soup.select('.MapHomecardWrapper')
            log_callback(f"[Redfin Debug] Found {len(containers)} potential HomeCardContainer elements")
            
            # Look for address elements
            address_elems = soup.select('.bp-Homecard__Address') or soup.select('address')
            log_callback(f"[Redfin Debug] Found {len(address_elems)} address elements")
            if address_elems:
                for i, elem in enumerate(address_elems[:3]):
                    log_callback(f"[Redfin Debug] Address element {i} text: '{elem.get_text(strip=True)}'")
        
        # Log the number of results found
        if log_callback and search_results:
            log_callback(f"[Redfin] Found {len(search_results)} search results")
        elif log_callback:
            log_callback("[Redfin] No search results found. Page structure may have changed.")
            
            # As a last resort, try to find any element that might be a listing
            last_resort = soup.select('li') or soup.select('div.card') or soup.select('div[class*="card"]')
            if last_resort:
                search_results = last_resort
                log_callback(f"[Redfin Debug] Using {len(last_resort)} elements as a last resort")
        
        # Set total listings for progress tracking
        total_listings = len(search_results) if search_results else 0
        
        # Update progress
        if progress_callback:
            progress_callback(total_listings, 0, 0)
        
        # Process each search result
        for idx, result in enumerate(search_results or [], start=1):
            # Check if scraping should stop
            if not shared_state.scraping_active:
                if log_callback:
                    log_callback("[Redfin] Received stop signal, terminating gracefully...")
                break
            
            try:
                # Extract title - in Redfin's new UI, property name and address are in separate elements
                title_elem = result.select_one('.bp-Homecard__Address--propertyName')
                property_name = title_elem.text.strip() if title_elem else ''
                
                address_elem = result.select_one('.bp-Homecard__Address--address') or \
                              result.select_one('address')
                
                address_text = address_elem.text.strip() if address_elem else ''
                # Clean up the address text (remove "|" separator if present)
                if address_text and '|' in address_text:
                    address_text = address_text.split('|', 1)[1].strip()
                
                # If we have both property name and address, combine them
                if property_name and address_text:
                    title = f"{property_name} - {address_text}"
                    address = address_text
                elif address_text:
                    title = address_text
                    address = address_text
                elif property_name:
                    title = property_name
                    address = property_name
                else:
                    # Fallback to old methods
                    title_tag = result.select_one('.homeAddressV2') or \
                               result.select_one('.homeAddress') or \
                               result.select_one('.address') or \
                               result.select_one('a[data-rf-test-id="home-card-link"]')
                    
                    title = title_tag.text.strip() if title_tag else ''
                    address = title
                
                # Debug the extracted title and address
                if log_callback:
                    log_callback(f"[Redfin Debug] Extracted property name: '{property_name}'")
                    log_callback(f"[Redfin Debug] Extracted address text: '{address_text}'")
                    log_callback(f"[Redfin Debug] Final title: '{title}'")
                    log_callback(f"[Redfin Debug] Final address: '{address}'")
                
                # If title is still empty, attempt to get it from other parts of the card
                if not title:
                    # Try to directly find text within the result that might be an address
                    all_text = result.get_text(separator='|', strip=True).split('|')
                    if log_callback:
                        log_callback(f"[Redfin Debug] Card text: {all_text}")
                    
                    # Look for text that might be an address (contains digits and words)
                    for text in all_text:
                        text = text.strip()
                        # Check if this text might be an address - usually contains digits and letters
                        if re.search(r'\d+.*[a-zA-Z]', text) and not re.search(r'^\$|sqft|bed|bath', text, re.IGNORECASE):
                            title = text
                            address = text
                            if log_callback:
                                log_callback(f"[Redfin Debug] Found potential address text: '{title}'")
                            break
                
                # Extract link
                link_tag = result.select_one('a[data-rf-test-id="home-card-link"]') or \
                          result.select_one('a.link-block') or \
                          result.select_one('a')  # Fallback to any link
                
                link = ""
                if link_tag and 'href' in link_tag.attrs:
                    link = link_tag['href']
                    # Make sure link is absolute
                    if link and not link.startswith('http'):
                        link = f"https://www.redfin.com{link}"
                
                # Debug the extracted link
                if log_callback:
                    log_callback(f"[Redfin Debug] Extracted link: '{link}'")
                
                # Extract price - Redfin's new UI shows prices separately for different unit types
                smallest_unit_elem = result.select_one('.bp-Homecard__SmallestUnit')
                larger_units_elem = result.select_one('.bp-Homecard__LargerUnits')
                
                price = ""
                beds = ""
                baths = ""
                
                # Parse from the smallest unit first (usually 1bd)
                if smallest_unit_elem:
                    smallest_unit_text = smallest_unit_elem.text.strip()
                    if log_callback:
                        log_callback(f"[Redfin Debug] Smallest unit text: '{smallest_unit_text}'")
                    
                    # Look for bed count and price like "1 bd: $3,741"
                    small_unit_match = re.search(r'(\d+)\s*bd:?\s*\$([0-9,]+)', smallest_unit_text)
                    if small_unit_match:
                        beds = small_unit_match.group(1)
                        price = f"${small_unit_match.group(2)}"
                
                # If we didn't find price yet, try the old selectors
                if not price:
                    price_tag = result.select_one('.homePriceV2') or \
                               result.select_one('.homePrice') or \
                               result.select_one('.price') or \
                               result.select_one('span[data-rf-test-id="home-card-price"]')
                    
                    price = price_tag.text.strip() if price_tag else ''
                
                # Debug the extracted price
                if log_callback:
                    log_callback(f"[Redfin Debug] Extracted price: '{price}'")
                    if smallest_unit_elem:
                        log_callback(f"[Redfin Debug] Smallest unit element found with text: '{smallest_unit_elem.text.strip()}'")
                    if larger_units_elem:
                        log_callback(f"[Redfin Debug] Larger units element found with text: '{larger_units_elem.text.strip()}'")
                
                # Extract details about larger units (if available)
                if larger_units_elem:
                    larger_units_text = larger_units_elem.text.strip()
                    # Look for patterns like "2 bd: $6,046"
                    larger_unit_match = re.search(r'(\d+)\s*bd:?\s*\$([0-9,]+)', larger_units_text)
                    if larger_unit_match and not beds:
                        beds = larger_unit_match.group(1)
                        if not price:
                            price = f"${larger_unit_match.group(2)}"
                
                # If still no beds/baths, check for them in other elements
                if not beds or not baths:
                    # Look for aria-label which often contains this information
                    aria_label = result.get('aria-label', '')
                    if aria_label:
                        # Check for patterns like "1-2 bed, 1-2 bath"
                        bed_match = re.search(r'(\d+(?:-\d+)?)\s*bed', aria_label)
                        bath_match = re.search(r'(\d+(?:-\d+)?)\s*bath', aria_label)
                        
                        if bed_match and not beds:
                            beds = bed_match.group(1)
                        if bath_match and not baths:
                            baths = bath_match.group(1)
                
                # Try to extract from JSON-LD data if available
                json_ld_script = result.select_one('script[type="application/ld+json"]')
                if json_ld_script:
                    try:
                        json_data = json.loads(json_ld_script.string)
                        if isinstance(json_data, list):
                            for item in json_data:
                                # Check for number of rooms
                                if 'numberOfRooms' in item:
                                    if not beds:
                                        beds = item['numberOfRooms']
                                # Check for price
                                if 'offers' in item and 'price' in item['offers']:
                                    if not price:
                                        price = item['offers']['price']
                    except (json.JSONDecodeError, AttributeError) as e:
                        if log_callback:
                            log_callback(f"[Redfin Debug] Error parsing JSON-LD: {e}")
                
                # Fallback to using other detail extraction methods
                if not beds or not baths:
                    details_tag = result.select_one('.HomeStatsV2') or \
                                 result.select_one('.HomeStats') or \
                                 result.select_one('.stats') or \
                                 result.select('.statsValue')
                    
                    if details_tag:
                        # If we got multiple elements, process each one
                        if isinstance(details_tag, list):
                            details_text = " ".join([d.text.strip() for d in details_tag])
                        else:
                            details_text = details_tag.text.strip()
                        
                        # Extract beds, baths, sqft using regex
                        if not beds:
                            beds_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:bed|bd)', details_text, re.IGNORECASE)
                            if beds_match:
                                beds = beds_match.group(1)
                        
                        if not baths:
                            baths_match = re.search(r'(\d+(?:\.\d+)?)\s*(?:bath|ba)', details_text, re.IGNORECASE)
                            if baths_match:
                                baths = baths_match.group(1)
                
                # Extract image - try to find in carousel or picture elements
                img_tag = result.select_one('.bp-Homecard__Photo--image') or \
                         result.select_one('picture img') or \
                         result.select_one('img') or \
                         result.select_one('[data-test="property-image"]')
                
                img_url = img_tag.get('src', '') if img_tag else ''
                
                if log_callback:
                    log_callback(f"[Redfin Debug] Image URL: '{img_url}'")
                
                # Extract post date or listing age
                post_date = ""
                listing_age = ""
                
                # Try to find badge elements (often contain "NEW" or days on market)
                badge_elem = result.select_one('.Badge--new') or \
                            result.select_one('.ListingAge') or \
                            result.select_one('.listingAge') or \
                            result.select_one('[data-rf-test-id="home-card-listing-age"]')
                
                if badge_elem:
                    listing_age = badge_elem.text.strip()
                    # Try to extract just the days if it's in a format like "Listed 3 days ago"
                    days_match = re.search(r'(\d+)\s*day', listing_age, re.IGNORECASE)
                    if days_match:
                        days = int(days_match.group(1))
                        post_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
                    elif "NEW" in listing_age.upper():
                        post_date = datetime.now().strftime('%Y-%m-%d')
                        listing_age = "New today"
                
                # If we still don't have an address or title, use the link as a uniqueness factor
                if not title and not address and link:
                    # Extract property ID from link
                    url_parts = link.split('/')
                    property_id = url_parts[-1] if url_parts else 'unknown'
                    title = f"Redfin Property {property_id}"
                    address = title
                    if log_callback:
                        log_callback(f"[Redfin Debug] Using fallback title from link: '{title}'")
                
                # If we still have no title/address and no link, create a unique identifier
                if not title and not address and not link:
                    title = f"Redfin Listing {idx}"
                    address = title
                    if log_callback:
                        log_callback(f"[Redfin Debug] Using fallback title from index: '{title}'")
                
                # Construct the listing data
                listing_data = {
                    'Title': title,
                    'Price': price,
                    'Address': address,
                    'Link': link,
                    'first_seen': datetime.now().strftime('%Y-%m-%d'),
                    'source': 'Redfin',
                    'Source': 'Redfin',  # Add this to match the format used in get_listing_key
                    'url': link,
                    'bedrooms': beds,
                    'bathrooms': baths,
                    'description': '',  # Would need to visit detail page for this
                    'image_url': img_url,
                    'Image_Url': img_url,  # Add this field to match the case used in save_listing
                    'post_date': post_date,
                    'listing_age': listing_age
                }
                
                # Check for duplicate and save to database
                is_dup, existing = is_duplicate_listing(db_conn, listing_data, log_callback)
                
                if not is_dup:
                    save_listing(db_conn, listing_data, log_callback)
                    new_listings_count += 1
                    if log_callback:
                        log_callback(f"[Redfin] New listing found: {title} at {price}")
                elif log_callback:
                    log_callback(f"[Redfin] Duplicate listing found: {title}")
                
                # Update processed count and send progress update
                total_listings_processed += 1
                if progress_callback:
                    progress_callback(total_listings, total_listings_processed, new_listings_count)
                
                # Sleep a short time between listings to be gentle on the server
                time.sleep(random.uniform(0.5, 1.5))
                
            except Exception as e:
                if log_callback:
                    log_callback(f"[Redfin] Error processing listing {idx}: {str(e)}")
                
                # Continue to the next listing
                continue
        
        if log_callback:
            log_callback(f"[Redfin] Processed {total_listings_processed} listings, found {new_listings_count} new listings")
    
    except Exception as e:
        if log_callback:
            log_callback(f"[Redfin] Error during scraping: {str(e)}")
    
    finally:
        # Clean up
        try:
            driver.quit()
        except:
            pass
        
        # Send final progress update
        if progress_callback:
            progress_callback(total_listings_processed, total_listings_processed, new_listings_count)
        
        if log_callback:
            log_callback(f"[Redfin] Thread {thread_id} completed") 