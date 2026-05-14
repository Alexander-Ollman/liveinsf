from flask import Flask, render_template, jsonify, request, redirect, url_for
from flask_socketio import SocketIO
import threading
import sqlite3
import time
import json
import os
from datetime import datetime
import pandas as pd
import shared_state
from scraper import setup_database, clean_database, export_to_excel, scrape_craigslist, scrape_apartments_com, scrape_zillow, scrape_redfin

# Initialize Flask app
app = Flask(__name__)
app.config['SECRET_KEY'] = 'house_hunting_secret_key'
socketio = SocketIO(app, async_mode='gevent', cors_allowed_origins="*", logger=True, engineio_logger=True)

# Global variables to track scraping state
# scraping_active and scraping_threads now imported from shared_state
log_messages = []
listings_count = {'total': 0, 'craigslist': 0, 'apartments': 0, 'zillow': 0}

# Database setup
DB_PATH = 'listings.db'

def init_db():
    """Initialize the database with the correct schema."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
    CREATE TABLE IF NOT EXISTS listings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        price TEXT,
        address TEXT,
        bedrooms INTEGER,
        bathrooms REAL,
        source TEXT,
        url TEXT,
        link TEXT,
        description TEXT,
        first_seen TIMESTAMP DEFAULT (datetime('now', 'localtime')),
        image_url TEXT,
        added_date TIMESTAMP DEFAULT (datetime('now', 'localtime')),
        neighborhood TEXT,
        unit TEXT,
        duplicate_key TEXT
    )
    ''')
    
    # Create table for recently removed listings
    c.execute('''
    CREATE TABLE IF NOT EXISTS recently_removed (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        original_id INTEGER,
        title TEXT NOT NULL,
        price TEXT,
        address TEXT,
        source TEXT,
        url TEXT,
        link TEXT,
        neighborhood TEXT,
        removal_date TIMESTAMP DEFAULT (datetime('now', 'localtime')),
        reason TEXT,
        image_url TEXT,
        post_date TEXT,
        listing_age TEXT
    )
    ''')
    
    # Create table for settings
    c.execute('''
    CREATE TABLE IF NOT EXISTS settings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        value TEXT,
        description TEXT,
        updated_at TIMESTAMP DEFAULT (datetime('now', 'localtime'))
    )
    ''')
    
    # Check if settings table has default values
    c.execute("SELECT COUNT(*) FROM settings")
    if c.fetchone()[0] == 0:
        # Insert default scraping URLs
        c.execute('''
        INSERT INTO settings (name, value, description) VALUES 
        ('craigslist_url', 'https://sfbay.craigslist.org/search/san-francisco-ca/apa?lat=37.7757&lon=-122.4347&max_price=3800&minSqft=750&min_bedrooms=1&search_distance=0.5', 'URL for scraping Craigslist listings'),
        ('apartments_url', 'https://www.apartments.com/?sk=9a31e5717041635a4851d0da9d196159&bb=8o822ok-yOikngQ', 'URL for scraping Apartments.com listings'),
        ('zillow_url', 'https://www.zillow.com/homes/for_rent/?searchQueryState=%7B%22pagination%22%3A%7B%7D%2C%22isMapVisible%22%3Atrue%2C%22mapBounds%22%3A%7B%22west%22%3A-122.44736258177745%2C%22east%22%3A-122.4199396768092%2C%22south%22%3A37.767233215059505%2C%22north%22%3A37.785719925828026%7D%2C%22mapZoom%22%3A15%2C%22filterState%22%3A%7B%22price%22%3A%7B%22max%22%3A3800%7D%2C%22beds%22%3A%7B%22min%22%3A1%7D%2C%22sqft%22%3A%7B%22min%22%3A750%7D%7D%7D%7D', 'URL for scraping Zillow listings'),
        ('redfin_url', 'https://www.redfin.com/city/17151/CA/San-Francisco/filter/viewport=37.78349:37.76846:-122.42394:-122.44493,property-type=apartment,min-beds=1,min-sqft=750,max-price=3.8k', 'URL for scraping Redfin listings'),
        ('max_price', '3800', 'Maximum price for listings'),
        ('min_bedrooms', '1', 'Minimum number of bedrooms'),
        ('min_sqft', '750', 'Minimum square footage'),
        ('search_distance', '0.5', 'Search radius in miles'),
        ('map_ne_lat', '37.785719925828026', 'Northeast latitude of search area'),
        ('map_ne_lng', '-122.4199396768092', 'Northeast longitude of search area'),
        ('map_sw_lat', '37.767233215059505', 'Southwest latitude of search area'),
        ('map_sw_lng', '-122.44736258177745', 'Southwest longitude of search area')
        ''')
    
    # Create useful indices
    c.execute('CREATE INDEX IF NOT EXISTS idx_duplicate_key ON listings (duplicate_key)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_url ON listings (url)')
    
    # Check if recently_removed table has post_date and listing_age columns
    columns = [column[1] for column in c.execute("PRAGMA table_info(recently_removed)").fetchall()]
    
    # Add missing columns to recently_removed if needed
    if 'post_date' not in columns:
        c.execute("ALTER TABLE recently_removed ADD COLUMN post_date TEXT")
        print("Added missing column 'post_date' to recently_removed table")
    
    if 'listing_age' not in columns:
        c.execute("ALTER TABLE recently_removed ADD COLUMN listing_age TEXT")
        print("Added missing column 'listing_age' to recently_removed table")
    
    conn.commit()
    conn.close()
    print("Database initialized successfully.")

def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def emit_log(message):
    """Send a log message to the frontend via SocketIO."""
    timestamp = datetime.now().strftime('%H:%M:%S')
    log_entry = {'timestamp': timestamp, 'message': message}
    log_messages.append(log_entry)
    socketio.emit('log_update', log_entry)

def emit_progress(source, total, processed, new_added):
    """Send progress update to the frontend via SocketIO."""
    progress_data = {
        'source': source,
        'total': total,
        'processed': processed,
        'new_added': new_added
    }
    
    # Log the progress update for debugging
    print(f"Progress update: {source} - {processed}/{total} ({new_added} new listings)")
    
    # Emit the progress update event
    socketio.emit('progress_update', progress_data)
    
    # Update the global listings count
    with app.app_context():
        # Normalize source name to match the keys in listings_count
        source_key = source.lower()
        if source_key == 'apartments.com':
            source_key = 'apartments'
            
        listings_count[source_key] = new_added
        listings_count['total'] = sum([listings_count['craigslist'], listings_count['apartments'], listings_count['zillow']])
        socketio.emit('counts_update', listings_count)

def get_all_listings(page=1, per_page=20, filters=None):
    """Get all listings from the database with pagination and filtering."""
    conn = get_db_connection()
    offset = (page - 1) * per_page
    
    # Get database columns to determine which date column to use
    cursor = conn.cursor()
    columns = [column[1] for column in cursor.execute("PRAGMA table_info(listings)").fetchall()]
    date_column = "first_seen" if "first_seen" in columns else "added_date"
    
    query = "SELECT * FROM listings"
    params = []
    
    # Apply filters if provided
    if filters:
        where_clauses = []
        
        if filters.get('source'):
            where_clauses.append("source = ?")
            params.append(filters['source'])
            
        if filters.get('min_price') and filters['min_price'].isdigit():
            where_clauses.append("CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS INTEGER) >= ?")
            params.append(int(filters['min_price']))
            
        if filters.get('max_price') and filters['max_price'].isdigit():
            where_clauses.append("CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS INTEGER) <= ?")
            params.append(int(filters['max_price']))
            
        if filters.get('bedrooms') and filters['bedrooms'].isdigit() and 'bedrooms' in columns:
            where_clauses.append("bedrooms >= ?")
            params.append(int(filters['bedrooms']))
            
        if filters.get('bathrooms') and (filters['bathrooms'].isdigit() or filters['bathrooms'].replace('.', '', 1).isdigit()) and 'bathrooms' in columns:
            where_clauses.append("bathrooms >= ?")
            params.append(float(filters['bathrooms']))
            
        if filters.get('address'):
            where_clauses.append("address LIKE ?")
            params.append(f"%{filters['address']}%")
        
        if where_clauses:
            query += " WHERE " + " AND ".join(where_clauses)
    
    # Add ordering based on sort parameter
    sort_by = filters.get('sort_by') if filters else None
    
    # Handle different sorting options
    if sort_by:
        # Extract field and direction from sort_by parameter (field_direction)
        parts = sort_by.split('_')
        
        # Get the field to sort by
        if len(parts) >= 2 and parts[-1] in ['asc', 'desc']:
            direction = parts[-1].upper()
            field = '_'.join(parts[:-1])
        else:
            field = sort_by
            direction = 'DESC'  # Default direction
            
        # Map the frontend field names to actual database columns
        field_mapping = {
            'price': "CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS INTEGER)",
            'date': date_column,
            'title': 'title',
            'status': 'status',
            'address': 'address',
            'bedrooms': 'bedrooms',
            'bathrooms': 'bathrooms',
            'source': 'source'
        }
        
        # Apply the sort if the field is valid
        if field in field_mapping:
            db_field = field_mapping[field]
            query += f" ORDER BY {db_field} {direction}"
        else:
            # Default sorting if unrecognized field
            query += f" ORDER BY {date_column} DESC"
    else:
        # Default sorting by date, newest first
        query += f" ORDER BY {date_column} DESC"
    
    # Add pagination
    query += " LIMIT ? OFFSET ?"
    params.extend([per_page, offset])
    
    try:
        listings = conn.execute(query, params).fetchall()
    except Exception as e:
        app.logger.error(f"Error executing query: {e}")
        app.logger.error(f"Query was: {query}")
        app.logger.error(f"Params were: {params}")
        listings = []
    
    # Get total count for pagination
    count_query = "SELECT COUNT(*) FROM listings"
    if 'WHERE' in query:
        count_query += ' ' + query.split('WHERE')[1].split('ORDER BY')[0]
        
    try:
        total_count = conn.execute(count_query, params[:-2]).fetchone()[0]
    except Exception as e:
        app.logger.error(f"Error getting count: {e}")
        total_count = 0
    
    conn.close()
    return listings, total_count

def get_listing_counts():
    """Get counts of listings from each source."""
    conn = get_db_connection()
    cursor = conn.cursor()
    
    # Get total count
    cursor.execute("SELECT COUNT(*) FROM listings")
    total_count = cursor.fetchone()[0]
    
    # Get count by source
    cursor.execute("SELECT COUNT(*) FROM listings WHERE source = 'Craigslist'")
    craigslist_count = cursor.fetchone()[0]
    
    cursor.execute("SELECT COUNT(*) FROM listings WHERE source = 'Apartments.com'")
    apartments_count = cursor.fetchone()[0]
    
    cursor.execute("SELECT COUNT(*) FROM listings WHERE source = 'Zillow'")
    zillow_count = cursor.fetchone()[0]
    
    conn.close()
    
    return {
        'total': total_count,
        'craigslist': craigslist_count,
        'apartments': apartments_count,
        'zillow': zillow_count
    }

def start_scraping_threads(sources=None):
    """Start the scraping threads and set up callbacks for progress updates.
    
    Args:
        sources: Optional list of specific sources to scrape. If None, all sources are scraped.
    """
    if shared_state.scraping_active:
        emit_log("Scraping is already in progress")
        return False
    
    # Set up the database
    db_conn = setup_database()
    
    # Clean the database before starting (optional)
    removed = clean_database(db_conn)
    emit_log(f"Database cleanup complete. Removed {removed} duplicates.")
    
    # Update the global listings count
    global listings_count
    listings_count = get_listing_counts()
    socketio.emit('counts_update', listings_count)
    
    # Create callback functions for each source
    def craigslist_callback(total, processed, new_added):
        print(f"Craigslist callback: {processed}/{total} ({new_added} new)")
        emit_progress('Craigslist', total, processed, new_added)
    
    def apartments_callback(total, processed, new_added):
        print(f"Apartments.com callback: {processed}/{total} ({new_added} new)")
        emit_progress('Apartments.com', total, processed, new_added)
    
    def zillow_callback(total, processed, new_added):
        print(f"Zillow callback: {processed}/{total} ({new_added} new)")
        emit_progress('Zillow', total, processed, new_added)
    
    def redfin_callback(total, processed, new_added):
        print(f"Redfin callback: {processed}/{total} ({new_added} new)")
        emit_progress('Redfin', total, processed, new_added)
    
    # Initialize threads list
    threads_to_start = []
    
    # Create thread objects based on requested sources
    if sources is None or 'craigslist' in sources:
        craigslist_thread = threading.Thread(
            target=scrape_craigslist, 
            args=(db_conn, 1, emit_log, craigslist_callback)
        )
        threads_to_start.append(craigslist_thread)
    
    if sources is None or 'apartments' in sources:
        apartments_thread = threading.Thread(
            target=scrape_apartments_com, 
            args=(db_conn, 2, emit_log, apartments_callback)
        )
        threads_to_start.append(apartments_thread)
    
    if sources is None or 'zillow' in sources:
        zillow_thread = threading.Thread(
            target=scrape_zillow, 
            args=(db_conn, 3, emit_log, zillow_callback)
        )
        threads_to_start.append(zillow_thread)
    
    if sources is None or 'redfin' in sources:
        redfin_thread = threading.Thread(
            target=scrape_redfin, 
            args=(db_conn, 4, emit_log, redfin_callback)
        )
        threads_to_start.append(redfin_thread)
    
    # Start the threads
    emit_log(f"Starting scraper threads for: {sources if sources else 'all sources'}")
    for thread in threads_to_start:
        thread.start()
    
    # Set the global state
    shared_state.scraping_active = True
    shared_state.scraping_threads = threads_to_start
    
    # Start a monitoring thread to check completion
    def monitor_threads():
        for thread in shared_state.scraping_threads:
            thread.join()
        
        # All threads have completed
        
        # Check if this was a normal completion or a user-initiated stop
        was_stopped = not shared_state.scraping_active
        shared_state.scraping_active = False
        
        # Final database cleanup
        removed = clean_database(db_conn)
        emit_log(f"Final database cleanup complete. Removed {removed} duplicates.")
        
        # Close the database connection
        db_conn.close()
        
        # Update the listings count
        updated_counts = get_listing_counts()
        socketio.emit('counts_update', updated_counts)
        
        if was_stopped:
            emit_log("Scraping stopped by user. All threads have terminated safely.")
        else:
            emit_log("All scraping completed!")
        
        # Emit a scraping completed event to the client
        socketio.emit('scraping_complete', {
            'status': 'stopped' if was_stopped else 'completed',
            'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        })
    
    monitor_thread = threading.Thread(target=monitor_threads)
    monitor_thread.daemon = True
    monitor_thread.start()
    
    return True

@app.route('/')
def index():
    """Render the main page."""
    counts = get_listing_counts()
    return render_template('index.html', counts=counts, active_page='dashboard')

@app.route('/listings')
def listings():
    """Render the listings page."""
    # Get unique sources for the filters dropdown
    conn = get_db_connection()
    sources = [row[0] for row in conn.execute("SELECT DISTINCT source FROM listings").fetchall()]
    conn.close()
    
    return render_template('listings.html', sources=sources, active_page='listings')

@app.route('/export')
def export():
    """Export listings to Excel and offer download."""
    conn = get_db_connection()
    filename = export_to_excel(conn)
    conn.close()
    return render_template('export.html', filename=filename, active_page='export')

@app.route('/scrape')
def scrape():
    """Render the scraping management page."""
    counts = get_listing_counts()
    now = datetime.now()
    return render_template('scrape.html', counts=counts, active_page='scrape', now=now)

@app.route('/start-scraping', methods=['POST'])
def start_scraping():
    """Start the scraping process for all sources."""
    threading.Thread(target=start_scraping_threads).start()
    return redirect(url_for('index'))

@app.route('/api/start-scraping', methods=['POST'])
def api_start_scraping():
    """API endpoint to start the scraping process for all sources."""
    try:
        # Check if scraping is already active
        if shared_state.scraping_active:
            return jsonify({'success': False, 'message': 'Scraping is already in progress'})
            
        # Start the scraping threads in the background
        threading.Thread(target=start_scraping_threads).start()
        return jsonify({'success': True, 'message': 'Scraping process started successfully'})
    except Exception as e:
        app.logger.error(f"Error starting scraping: {str(e)}")
        return jsonify({'success': False, 'message': f'Error starting scraping: {str(e)}'})

@app.route('/api/start-scraping/<source>', methods=['POST'])
def api_start_single_source_scraping(source):
    """API endpoint to start scraping from a single source."""
    try:
        # Validate source
        if source not in ['craigslist', 'apartments', 'zillow', 'redfin']:
            return jsonify({'success': False, 'message': f'Invalid source: {source}'})
        
        # Check if scraping is already active
        if shared_state.scraping_active:
            return jsonify({'success': False, 'message': 'Scraping is already in progress'})
            
        # Start the scraping thread for this source only
        threading.Thread(target=start_scraping_threads, args=([source],)).start()
        return jsonify({'success': True, 'message': f'Scraping process started for {source}'})
    except Exception as e:
        app.logger.error(f"Error starting {source} scraping: {str(e)}")
        return jsonify({'success': False, 'message': f'Error starting {source} scraping: {str(e)}'})

@app.route('/api/listings')
def api_listings():
    """API endpoint to get listings with filtering and pagination."""
    try:
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        
        # Build filters
        filters = {}
        for key in ['source', 'min_price', 'max_price', 'bedrooms', 'bathrooms', 'address', 'sort_by']:
            if request.args.get(key):
                filters[key] = request.args.get(key)
        
        # Get database columns to determine what's available
        conn = get_db_connection()
        cursor = conn.cursor()
        columns = [column[1] for column in cursor.execute("PRAGMA table_info(listings)").fetchall()]
        
        # Get listings with pagination
        listings, total_count = get_all_listings(page, per_page, filters)
        
        # Get unique sources for filter dropdown
        sources = [row[0] for row in conn.execute("SELECT DISTINCT source FROM listings").fetchall()]
        conn.close()
        
        # Format listings as JSON
        listings_json = []
        for listing in listings:
            # Make sure the listing has a URL - use either url or link field
            url = None
            if 'url' in columns and 'url' in listing.keys() and listing['url']:
                url = listing['url']
            elif 'link' in columns and 'link' in listing.keys() and listing['link']:
                url = listing['link']
            
            # If no URL is found, use a placeholder
            if not url or url == '#' or url == '':
                # For Craigslist, construct a search URL
                if listing['source'] == 'Craigslist':
                    # Create a search URL using the title
                    search_term = listing['title'].replace(' ', '+')
                    url = f"https://sfbay.craigslist.org/search/apa?query={search_term}"
                # For Apartments.com, construct a search URL
                elif listing['source'] == 'Apartments.com':
                    search_term = listing['title'].replace(' ', '+')
                    url = f"https://www.apartments.com/san-francisco-ca/?query={search_term}"
                else:
                    url = '#'
            
            listing_data = {
                'id': listing['id'],
                'title': listing['title'],
                'price': listing['price'],
                'address': listing['address'] if 'address' in listing.keys() else '',
                'source': listing['source'] if 'source' in listing.keys() else 'Unknown',
                'url': url,
                'description': listing['description'] if 'description' in listing.keys() else '',
                'image_url': listing['image_url'] if 'image_url' in listing.keys() else ''
            }
            
            # Add status field if available
            if 'status' in columns and 'status' in listing.keys():
                listing_data['status'] = listing['status']
            else:
                listing_data['status'] = 'Existing'  # Default status
                
            # Add last_updated field if available
            if 'last_updated' in columns and 'last_updated' in listing.keys():
                listing_data['last_updated'] = listing['last_updated']
            
            # Handle different date formats
            if 'first_seen' in listing.keys():
                listing_data['first_seen'] = listing['first_seen']
            
            if 'added_date' in listing.keys():
                listing_data['added_date'] = listing['added_date']
                
            # Ensure at least one date field exists
            if 'first_seen' not in listing_data and 'added_date' not in listing_data:
                listing_data['added_date'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                
            # Add optional fields if they exist
            if 'bedrooms' in columns and 'bedrooms' in listing.keys():
                listing_data['bedrooms'] = listing['bedrooms']
            else:
                listing_data['bedrooms'] = 0
                
            if 'bathrooms' in columns and 'bathrooms' in listing.keys():
                listing_data['bathrooms'] = listing['bathrooms']
            else:
                listing_data['bathrooms'] = 0
                
            # Add listing age if available
            if 'listing_age' in columns and 'listing_age' in listing.keys():
                listing_data['listing_age'] = listing['listing_age']
            else:
                listing_data['listing_age'] = ''
                
            # Add post date if available
            if 'post_date' in columns and 'post_date' in listing.keys():
                listing_data['post_date'] = listing['post_date']
            else:
                listing_data['post_date'] = ''
                
            # Add source_urls if available
            if 'source_urls' in columns and 'source_urls' in listing.keys() and listing['source_urls']:
                try:
                    source_urls = json.loads(listing['source_urls'])
                    listing_data['source_urls'] = source_urls
                except (json.JSONDecodeError, TypeError):
                    listing_data['source_urls'] = {}
            else:
                # Create a default entry using the main source
                if listing['source'] and url:
                    listing_data['source_urls'] = {listing['source']: url}
                else:
                    listing_data['source_urls'] = {}
                
            listings_json.append(listing_data)
        
        # Calculate total pages
        total_pages = (total_count + per_page - 1) // per_page
        
        return jsonify({
            'listings': listings_json,
            'total_count': total_count,
            'total_pages': total_pages,
            'current_page': page,
            'sources': sources
        })
    except Exception as e:
        app.logger.error(f"Error in listings API: {str(e)}")
        return jsonify({
            'listings': [],
            'total_count': 0,
            'total_pages': 0,
            'current_page': 1,
            'sources': []
        })

@app.route('/api/counts')
def api_counts():
    """API endpoint to get listing counts."""
    return jsonify(get_listing_counts())

@app.route('/api/statistics')
def api_statistics():
    """API endpoint to get market statistics for the dashboard."""
    try:
        conn = get_db_connection()
        
        # Get database columns to determine what's available
        cursor = conn.cursor()
        columns = [column[1] for column in cursor.execute("PRAGMA table_info(listings)").fetchall()]
        
        # Get pricing statistics with error handling
        try:
            price_stats = conn.execute('''
                SELECT 
                    AVG(CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS REAL)) as avg_price,
                    MIN(CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS REAL)) as min_price,
                    MAX(CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS REAL)) as max_price
                FROM listings
                WHERE price IS NOT NULL AND price != '' 
                AND CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS REAL) > 0
            ''').fetchone()
        except Exception as e:
            app.logger.error(f"Error fetching price stats: {str(e)}")
            price_stats = {'avg_price': 0, 'min_price': 0, 'max_price': 0}
        
        # Calculate median price with better error handling
        try:
            prices = conn.execute('''
                SELECT CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS REAL) as price_value
                FROM listings
                WHERE price IS NOT NULL AND price != '' 
                AND CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS REAL) > 0
                ORDER BY price_value
            ''').fetchall()
            
            median_price = 0
            if prices:
                prices_list = [p['price_value'] for p in prices if p['price_value'] is not None]
                if prices_list:
                    n = len(prices_list)
                    if n % 2 == 0:
                        median_price = (prices_list[n//2 - 1] + prices_list[n//2]) / 2
                    else:
                        median_price = prices_list[n//2]
        except Exception as e:
            app.logger.error(f"Error calculating median price: {str(e)}")
            median_price = 0
        
        # Generate price distribution for chart with safer defaults
        min_price = price_stats['min_price'] if price_stats['min_price'] is not None else 0
        max_price = price_stats['max_price'] if price_stats['max_price'] is not None else 5000
        
        if min_price == max_price:
            # Avoid division by zero if all prices are the same
            min_price = max(0, min_price - 500)
            max_price = max_price + 500
        
        # Create 6 price ranges
        range_size = max(1, (max_price - min_price) / 6)  # Ensure non-zero range size
        price_ranges = []
        
        try:
            for i in range(6):
                start = min_price + (i * range_size)
                end = min_price + ((i + 1) * range_size)
                
                if i == 5:  # Make sure the last range includes the max price
                    end = max_price
                    
                # Round the ranges to nearest 100 for cleaner display
                start_rounded = round(start / 100) * 100
                end_rounded = round(end / 100) * 100
                
                count = conn.execute('''
                    SELECT COUNT(*) as count
                    FROM listings
                    WHERE 
                        price IS NOT NULL AND
                        CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS REAL) BETWEEN ? AND ?
                ''', (start, end)).fetchone()['count']
                
                price_ranges.append({
                    'range': f"${start_rounded:,.0f} - ${end_rounded:,.0f}",
                    'count': count
                })
        except Exception as e:
            app.logger.error(f"Error calculating price ranges: {str(e)}")
            # Provide default price ranges if calculation fails
            price_ranges = [
                {'range': '$0 - $1,000', 'count': 0},
                {'range': '$1,000 - $2,000', 'count': 0},
                {'range': '$2,000 - $3,000', 'count': 0},
                {'range': '$3,000 - $4,000', 'count': 0},
                {'range': '$4,000 - $5,000', 'count': 0},
                {'range': '$5,000+', 'count': 0}
            ]
        
        # Get bedroom distribution with error handling
        bedroom_distribution = []
        if 'bedrooms' in columns:
            try:
                bedroom_dist = conn.execute('''
                    SELECT bedrooms as value, COUNT(*) as count
                    FROM listings
                    WHERE bedrooms IS NOT NULL
                    GROUP BY bedrooms
                    ORDER BY bedrooms
                ''').fetchall()
                
                for item in bedroom_dist:
                    bedroom_label = "Studio" if item['value'] == 0 else f"{item['value']} BR"
                    bedroom_distribution.append({
                        'value': bedroom_label,
                        'count': item['count']
                    })
            except Exception as e:
                app.logger.error(f"Error getting bedroom distribution: {str(e)}")
        
        # Use default if no data
        if not bedroom_distribution:
            bedroom_distribution = [
                {'value': 'Studio', 'count': 0},
                {'value': '1 BR', 'count': 0},
                {'value': '2 BR', 'count': 0}
            ]
        
        # Get bathroom distribution with error handling
        bathroom_distribution = []
        if 'bathrooms' in columns:
            try:
                bathroom_dist = conn.execute('''
                    SELECT bathrooms as value, COUNT(*) as count
                    FROM listings
                    WHERE bathrooms IS NOT NULL
                    GROUP BY bathrooms
                    ORDER BY bathrooms
                ''').fetchall()
                
                for item in bathroom_dist:
                    bathroom_distribution.append({
                        'value': f"{item['value']} BA",
                        'count': item['count']
                    })
            except Exception as e:
                app.logger.error(f"Error getting bathroom distribution: {str(e)}")
        
        # Use default if no data
        if not bathroom_distribution:
            bathroom_distribution = [
                {'value': '1 BA', 'count': 0},
                {'value': '2 BA', 'count': 0}
            ]
        
        # Extract neighborhoods with error handling
        try:
            neighborhoods = []
            addresses = conn.execute('SELECT address FROM listings WHERE address IS NOT NULL AND address != ""').fetchall()
            
            for addr in addresses:
                address = addr['address']
                parts = address.split(',')
                if len(parts) >= 2:
                    neighborhood = parts[1].strip()
                    neighborhoods.append(neighborhood)
            
            from collections import Counter
            neighborhood_counts = Counter(neighborhoods)
            
            top_neighborhoods = neighborhood_counts.most_common(10)
            neighborhood_distribution = [
                {'neighborhood': neighborhood, 'count': count}
                for neighborhood, count in top_neighborhoods
            ]
            
            # Provide default if no neighborhoods found
            if not neighborhood_distribution:
                neighborhood_distribution = [
                    {'neighborhood': 'No data available', 'count': 0}
                ]
        except Exception as e:
            app.logger.error(f"Error calculating neighborhood distribution: {str(e)}")
            neighborhood_distribution = [
                {'neighborhood': 'Error fetching data', 'count': 0}
            ]
        
        conn.close()
        
        return jsonify({
            'avg_price': price_stats['avg_price'] or 0,
            'median_price': median_price,
            'min_price': min_price,
            'max_price': max_price,
            'price_distribution': price_ranges,
            'bedroom_distribution': bedroom_distribution,
            'bathroom_distribution': bathroom_distribution,
            'neighborhood_distribution': neighborhood_distribution
        })
    
    except Exception as e:
        app.logger.error(f"Error in statistics API: {str(e)}")
        return jsonify({
            'avg_price': 0,
            'median_price': 0,
            'min_price': 0,
            'max_price': 0,
            'price_distribution': [{'range': '$0 - $0', 'count': 0}],
            'bedroom_distribution': [{'value': 'No data', 'count': 0}],
            'bathroom_distribution': [{'value': 'No data', 'count': 0}],
            'neighborhood_distribution': [{'neighborhood': 'No data', 'count': 0}]
        })

@socketio.on('connect')
def handle_connect():
    """Handle WebSocket connection."""
    # Send the current log to the newly connected client
    for log_entry in log_messages:
        socketio.emit('log_update', log_entry, to=request.sid)
    
    # Send current scraping state
    socketio.emit('scraping_status', {'active': shared_state.scraping_active}, to=request.sid)
    
    # Send current counts
    socketio.emit('counts_update', get_listing_counts(), to=request.sid)

@app.route('/api/listing/<int:listing_id>', methods=['DELETE'])
def delete_listing(listing_id):
    conn = get_db_connection()
    conn.execute('DELETE FROM listings WHERE id = ?', (listing_id,))
    conn.commit()
    conn.close()
    return jsonify({'success': True})

# Add this new function to check and upgrade the database if needed
def check_and_upgrade_db():
    """Check if database needs upgrading and add missing columns if necessary."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    
    # Check if recently_removed table exists
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='recently_removed'")
    if not c.fetchone():
        print("Creating recently_removed table")
        c.execute('''
        CREATE TABLE IF NOT EXISTS recently_removed (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            original_id INTEGER,
            title TEXT NOT NULL,
            price TEXT,
            address TEXT,
            source TEXT,
            url TEXT,
            link TEXT,
            neighborhood TEXT,
            removal_date TIMESTAMP DEFAULT (datetime('now', 'localtime')),
            reason TEXT,
            image_url TEXT,
            post_date TEXT,
            listing_age TEXT
        )
        ''')
    
    # Check if settings table exists
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='settings'")
    if not c.fetchone():
        print("Creating settings table")
        c.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            value TEXT,
            description TEXT,
            updated_at TIMESTAMP DEFAULT (datetime('now', 'localtime'))
        )
        ''')
        
        # Insert default scraping URLs and parameters
        c.execute('''
        INSERT INTO settings (name, value, description) VALUES 
        ('craigslist_url', 'https://sfbay.craigslist.org/search/san-francisco-ca/apa?lat=37.7757&lon=-122.4347&max_price=3800&minSqft=750&min_bedrooms=1&search_distance=0.5', 'URL for scraping Craigslist listings'),
        ('apartments_url', 'https://www.apartments.com/?sk=9a31e5717041635a4851d0da9d196159&bb=8o822ok-yOikngQ', 'URL for scraping Apartments.com listings'),
        ('zillow_url', 'https://www.zillow.com/homes/for_rent/?searchQueryState=%7B%22pagination%22%3A%7B%7D%2C%22isMapVisible%22%3Atrue%2C%22mapBounds%22%3A%7B%22west%22%3A-122.44736258177745%2C%22east%22%3A-122.4199396768092%2C%22south%22%3A37.767233215059505%2C%22north%22%3A37.785719925828026%7D%2C%22mapZoom%22%3A15%2C%22filterState%22%3A%7B%22price%22%3A%7B%22max%22%3A3800%7D%2C%22beds%22%3A%7B%22min%22%3A1%7D%2C%22sqft%22%3A%7B%22min%22%3A750%7D%7D%7D%7D', 'URL for scraping Zillow listings'),
        ('redfin_url', 'https://www.redfin.com/city/17151/CA/San-Francisco/filter/viewport=37.78349:37.76846:-122.42394:-122.44493,property-type=apartment,min-beds=1,min-sqft=750,max-price=3.8k', 'URL for scraping Redfin listings'),
        ('max_price', '3800', 'Maximum price for listings'),
        ('min_bedrooms', '1', 'Minimum number of bedrooms'),
        ('min_sqft', '750', 'Minimum square footage'),
        ('search_distance', '0.5', 'Search radius in miles'),
        ('map_ne_lat', '37.785719925828026', 'Northeast latitude of search area'),
        ('map_ne_lng', '-122.4199396768092', 'Northeast longitude of search area'),
        ('map_sw_lat', '37.767233215059505', 'Southwest latitude of search area'),
        ('map_sw_lng', '-122.44736258177745', 'Southwest longitude of search area')
        ''')
    else:
        # Check if we need to add the new parameter settings
        c.execute("SELECT COUNT(*) FROM settings WHERE name='max_price'")
        if c.fetchone()[0] == 0:
            c.execute('''
            INSERT INTO settings (name, value, description) VALUES 
            ('max_price', '3800', 'Maximum price for listings'),
            ('min_bedrooms', '1', 'Minimum number of bedrooms'),
            ('min_sqft', '750', 'Minimum square footage'),
            ('search_distance', '0.5', 'Search radius in miles')
            ''')
        
        # Check if we need to add the map coordinate settings
        c.execute("SELECT COUNT(*) FROM settings WHERE name='map_ne_lat'")
        if c.fetchone()[0] == 0:
            c.execute('''
            INSERT INTO settings (name, value, description) VALUES 
            ('map_ne_lat', '37.785719925828026', 'Northeast latitude of search area'),
            ('map_ne_lng', '-122.4199396768092', 'Northeast longitude of search area'),
            ('map_sw_lat', '37.767233215059505', 'Southwest latitude of search area'),
            ('map_sw_lng', '-122.44736258177745', 'Southwest longitude of search area')
            ''')
        
        # Ensure zillow_url setting exists
        c.execute("SELECT COUNT(*) FROM settings WHERE name='zillow_url'")
        if c.fetchone()[0] == 0:
            c.execute('''
            INSERT INTO settings (name, value, description) VALUES 
            ('zillow_url', 'https://www.zillow.com/homes/for_rent/?searchQueryState=%7B%22pagination%22%3A%7B%7D%2C%22isMapVisible%22%3Atrue%2C%22mapBounds%22%3A%7B%22west%22%3A-122.44736258177745%2C%22east%22%3A-122.4199396768092%2C%22south%22%3A37.767233215059505%2C%22north%22%3A37.785719925828026%7D%2C%22mapZoom%22%3A15%2C%22filterState%22%3A%7B%22price%22%3A%7B%22max%22%3A3800%7D%2C%22beds%22%3A%7B%22min%22%3A1%7D%2C%22sqft%22%3A%7B%22min%22%3A750%7D%7D%7D', 'URL for scraping Zillow listings')
            ''')
            
        # Ensure redfin_url setting exists
        c.execute("SELECT COUNT(*) FROM settings WHERE name='redfin_url'")
        if c.fetchone()[0] == 0:
            c.execute('''
            INSERT INTO settings (name, value, description) VALUES 
            ('redfin_url', 'https://www.redfin.com/city/17151/CA/San-Francisco/filter/viewport=37.78349:37.76846:-122.42394:-122.44493,property-type=apartment,min-beds=1,min-sqft=750,max-price=3.8k', 'URL for scraping Redfin listings')
            ''')
    
    # Get existing columns
    columns = [column[1] for column in c.execute("PRAGMA table_info(listings)").fetchall()]
    
    # Define all expected columns and their types
    expected_columns = {
        # Core columns from both schemas
        'id': 'INTEGER PRIMARY KEY AUTOINCREMENT',
        'title': 'TEXT NOT NULL',
        'price': 'TEXT',
        'address': 'TEXT',
        'source': 'TEXT',
        'first_seen': 'TIMESTAMP',
        
        # From app.py schema
        'bedrooms': 'INTEGER',
        'bathrooms': 'REAL',
        'url': 'TEXT',
        'description': 'TEXT',
        'image_url': 'TEXT',
        'added_date': 'TIMESTAMP',
        
        # From scraper.py schema
        'neighborhood': 'TEXT',
        'link': 'TEXT',
        'unit': 'TEXT',
        'duplicate_key': 'TEXT',
        
        # New columns for status tracking
        'status': 'TEXT',
        'last_updated': 'TIMESTAMP',
        'post_date': 'TEXT',
        'listing_age': 'TEXT'
    }
    
    # Check and add missing columns
    for column_name, column_type in expected_columns.items():
        if column_name not in columns and column_name != 'id':  # Skip id as it's handled at table creation
            print(f"Adding missing column: {column_name}")
            c.execute(f"ALTER TABLE listings ADD COLUMN {column_name} {column_type}")
    
    # Create useful indices
    c.execute('CREATE INDEX IF NOT EXISTS idx_duplicate_key ON listings (duplicate_key)')
    c.execute('CREATE INDEX IF NOT EXISTS idx_url ON listings (url)')
    
    # Set defaults for timestamp fields if they're empty
    if 'added_date' in columns:
        c.execute("UPDATE listings SET added_date = datetime('now', 'localtime') WHERE added_date IS NULL")
    
    if 'first_seen' in columns:
        c.execute("UPDATE listings SET first_seen = COALESCE(added_date, datetime('now', 'localtime')) WHERE first_seen IS NULL")
    
    # Set status for existing records if the column was just added
    if 'status' in expected_columns and 'status' not in columns:
        c.execute("UPDATE listings SET status = 'Existing' WHERE status IS NULL")
    
    # Set last_updated for existing records if the column was just added
    if 'last_updated' in expected_columns and 'last_updated' not in columns:
        c.execute("UPDATE listings SET last_updated = COALESCE(added_date, first_seen, datetime('now', 'localtime')) WHERE last_updated IS NULL")
    
    conn.commit()
    conn.close()
    print("Database check and upgrade completed.")

@app.route('/removed')
def removed_listings():
    """Page for viewing recently removed listings."""
    return render_template('removed.html')

@app.route('/api/removed-listings')
def api_removed_listings():
    """API endpoint to get recently removed listings with pagination."""
    try:
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        
        conn = get_db_connection()
        
        # Get removed listings with pagination
        offset = (page - 1) * per_page
        query = "SELECT * FROM recently_removed ORDER BY removal_date DESC LIMIT ? OFFSET ?"
        removed_listings = conn.execute(query, (per_page, offset)).fetchall()
        
        # Get total count for pagination
        total_count = conn.execute("SELECT COUNT(*) FROM recently_removed").fetchone()[0]
        
        # Format listings as JSON
        listings_json = []
        for listing in removed_listings:
            listing_data = {
                'id': listing['id'],
                'original_id': listing['original_id'],
                'title': listing['title'],
                'price': listing['price'],
                'address': listing['address'] if 'address' in listing.keys() else '',
                'source': listing['source'],
                'url': listing['url'],
                'neighborhood': listing['neighborhood'] if 'neighborhood' in listing.keys() else '',
                'removal_date': listing['removal_date'],
                'reason': listing['reason'],
                'image_url': listing['image_url'] if 'image_url' in listing.keys() else '',
                'post_date': listing['post_date'] if 'post_date' in listing.keys() else '',
                'listing_age': listing['listing_age'] if 'listing_age' in listing.keys() else ''
            }
            listings_json.append(listing_data)
        
        # Calculate total pages
        total_pages = (total_count + per_page - 1) // per_page
        
        conn.close()
        
        return jsonify({
            'removed_listings': listings_json,
            'total_count': total_count,
            'total_pages': total_pages,
            'current_page': page
        })
    except Exception as e:
        app.logger.error(f"Error in removed listings API: {str(e)}")
        return jsonify({
            'removed_listings': [],
            'total_count': 0,
            'total_pages': 0,
            'current_page': 1
        })

@app.route('/api/removed-listing/<int:listing_id>', methods=['DELETE'])
def delete_removed_listing(listing_id):
    """Delete a removed listing from the recently_removed table."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Delete the listing
        cursor.execute("DELETE FROM recently_removed WHERE id = ?", (listing_id,))
        conn.commit()
        
        conn.close()
        return jsonify({'success': True})
    except Exception as e:
        app.logger.error(f"Error deleting removed listing: {str(e)}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/clear-removed-listings', methods=['DELETE'])
def clear_removed_listings():
    """Delete all listings from the recently_removed table."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Delete all listings
        cursor.execute("DELETE FROM recently_removed")
        conn.commit()
        
        # Get how many rows were deleted
        count = cursor.rowcount if hasattr(cursor, 'rowcount') else 0
        
        conn.close()
        return jsonify({'success': True, 'count': count})
    except Exception as e:
        app.logger.error(f"Error clearing removed listings: {str(e)}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/clear-all-listings', methods=['DELETE'])
def clear_all_listings():
    """Delete all listings from the listings table."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Get count before deletion for reporting
        count = conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        
        # Move listings to recently_removed table before deleting
        cursor.execute("""
            INSERT INTO recently_removed (original_id, title, price, address, source, url, link, neighborhood, reason, image_url, post_date, listing_age)
            SELECT id, title, price, address, source, url, link, neighborhood, 'Bulk deletion', image_url, post_date, listing_age FROM listings
        """)
        
        # Delete all listings
        cursor.execute("DELETE FROM listings")
        conn.commit()
        
        conn.close()
        return jsonify({'success': True, 'count': count})
    except Exception as e:
        app.logger.error(f"Error clearing all listings: {str(e)}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/check-removed', methods=['POST'])
def api_check_removed():
    """API endpoint to check for removed listings manually."""
    try:
        # Create a database connection
        db_conn = setup_database()
        
        # Import the check_deleted_listings function
        from scraper import check_deleted_listings
        
        # Define a log callback to store messages
        log_messages = []
        def log_callback(msg):
            log_messages.append(msg)
        
        # Check for deleted listings
        removed_count = check_deleted_listings(db_conn, log_callback)
        
        return jsonify({
            'success': True,
            'removed_count': removed_count,
            'log_messages': log_messages
        })
    except Exception as e:
        app.logger.error(f"Error checking for removed listings: {str(e)}")
        return jsonify({
            'success': False,
            'error': str(e)
        })

@app.route('/settings')
def settings():
    """Render the settings page."""
    conn = get_db_connection()
    settings = conn.execute("SELECT * FROM settings").fetchall()
    conn.close()
    return render_template('settings.html', settings=settings, active_page='settings')

@app.route('/api/settings')
def api_settings():
    """API endpoint to get all settings."""
    conn = get_db_connection()
    settings = conn.execute("SELECT * FROM settings").fetchall()
    conn.close()
    
    settings_list = []
    for setting in settings:
        settings_list.append({
            'id': setting['id'],
            'name': setting['name'],
            'value': setting['value'],
            'description': setting['description'],
            'updated_at': setting['updated_at']
        })
    
    return jsonify({'settings': settings_list})

@app.route('/api/settings/<name>', methods=['GET', 'PUT'])
def api_setting(name):
    """API endpoint to get or update a specific setting."""
    conn = get_db_connection()
    
    if request.method == 'GET':
        setting = conn.execute("SELECT * FROM settings WHERE name = ?", (name,)).fetchone()
        conn.close()
        
        if not setting:
            return jsonify({'error': 'Setting not found'}), 404
        
        return jsonify({
            'id': setting['id'],
            'name': setting['name'],
            'value': setting['value'],
            'description': setting['description'],
            'updated_at': setting['updated_at']
        })
    
    elif request.method == 'PUT':
        data = request.get_json()
        if not data or 'value' not in data:
            return jsonify({'error': 'Value is required'}), 400
        
        try:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE settings SET value = ?, updated_at = datetime('now', 'localtime') WHERE name = ?",
                (data['value'], name)
            )
            conn.commit()
            
            # Get the updated setting
            setting = conn.execute("SELECT * FROM settings WHERE name = ?", (name,)).fetchone()
            conn.close()
            
            if not setting:
                return jsonify({'error': 'Setting not found'}), 404
            
            return jsonify({
                'id': setting['id'],
                'name': setting['name'],
                'value': setting['value'],
                'description': setting['description'],
                'updated_at': setting['updated_at']
            })
        
        except Exception as e:
            conn.close()
            return jsonify({'error': str(e)}), 500

@app.route('/api/settings/by_name/<name>', methods=['GET', 'PUT'])
def api_setting_by_name(name):
    """API endpoint to get or update a specific setting by name."""
    conn = get_db_connection()
    
    if request.method == 'GET':
        setting = conn.execute("SELECT * FROM settings WHERE name = ?", (name,)).fetchone()
        conn.close()
        
        if not setting:
            return jsonify({'error': 'Setting not found'}), 404
        
        return jsonify({
            'id': setting['id'],
            'name': setting['name'],
            'value': setting['value'],
            'description': setting['description'],
            'updated_at': setting['updated_at']
        })
    
    elif request.method == 'PUT':
        data = request.get_json()
        if not data or 'value' not in data:
            return jsonify({'error': 'Value is required'}), 400
        
        try:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE settings SET value = ?, updated_at = datetime('now', 'localtime') WHERE name = ?",
                (data['value'], name)
            )
            conn.commit()
            
            # Get the updated setting
            setting = conn.execute("SELECT * FROM settings WHERE name = ?", (name,)).fetchone()
            conn.close()
            
            if not setting:
                return jsonify({'error': 'Setting not found'}), 404
            
            return jsonify({
                'id': setting['id'],
                'name': setting['name'],
                'value': setting['value'],
                'description': setting['description'],
                'updated_at': setting['updated_at']
            })
        
        except Exception as e:
            conn.close()
            return jsonify({'error': str(e)}), 500

@app.route('/api/update-search-params', methods=['POST'])
def api_update_search_params():
    """API endpoint to update all search parameters at once."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'error': 'No data provided'}), 400
        
        # Expected parameters
        expected_params = ['max_price', 'min_bedrooms', 'min_sqft', 'search_distance']
        
        # Validate that all parameters are present
        for param in expected_params:
            if param not in data:
                return jsonify({'error': f'Missing parameter: {param}'}), 400
        
        # Connect to database
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Update all parameters in a single transaction
        cursor.execute("BEGIN TRANSACTION")
        for param in expected_params:
            cursor.execute(
                "UPDATE settings SET value = ?, updated_at = datetime('now', 'localtime') WHERE name = ?",
                (data[param], param)
            )
        
        # Update URLs with new parameters
        try:
            # Get the current URLs as templates
            max_price = data['max_price']
            min_bedrooms = data['min_bedrooms']
            min_sqft = data['min_sqft']
            search_distance = data['search_distance']
            
            # Update Craigslist URL with new parameters
            craigslist_url = (f"https://sfbay.craigslist.org/search/san-francisco-ca/apa"
                              f"?lat=37.7757&lon=-122.4347"
                              f"&max_price={max_price}&minSqft={min_sqft}"
                              f"&min_bedrooms={min_bedrooms}&search_distance={search_distance}")
            
            cursor.execute(
                "UPDATE settings SET value = ?, updated_at = datetime('now', 'localtime') WHERE name = ?",
                (craigslist_url, 'craigslist_url')
            )
        except Exception as e:
            app.logger.error(f"Error updating URLs: {str(e)}")
        
        # Commit all changes
        cursor.execute("COMMIT")
        
        conn.close()
        
        return jsonify({
            'success': True,
            'message': 'Search parameters updated successfully'
        })
        
    except Exception as e:
        app.logger.error(f"Error updating search parameters: {str(e)}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/stop-scraping', methods=['POST'])
def api_stop_scraping():
    """API endpoint to stop all active scraping threads."""
    try:
        if not shared_state.scraping_active or not shared_state.scraping_threads:
            return jsonify({'success': False, 'message': 'No active scraping to stop'})
        
        # Set flag to stop scraping
        shared_state.scraping_active = False
        
        # Log the stop action
        emit_log("Stopping all scraping operations. Please wait for threads to terminate safely...")
        
        # We don't forcefully terminate threads as this could lead to database corruption
        # Instead, we set the flag and let threads terminate at safe points
        
        return jsonify({'success': True, 'message': 'Stop signal sent to scraping threads'})
    except Exception as e:
        app.logger.error(f"Error stopping scraping: {str(e)}")
        return jsonify({'success': False, 'message': f'Error stopping scraping: {str(e)}'})

@app.route('/api/scraping-status', methods=['GET'])
def api_scraping_status():
    """Return the current scraping status."""
    return jsonify({
        'active': shared_state.scraping_active,
        'thread_count': len(shared_state.scraping_threads) if shared_state.scraping_threads else 0
    })

@app.route('/api/similar-addresses', methods=['GET'])
def api_similar_addresses():
    """Get listings with similar addresses for debugging purposes."""
    conn = get_db_connection()
    cursor = conn.cursor()
    
    # Get listings with similar_addresses that aren't empty
    cursor.execute("""
        SELECT id, title, address, duplicate_key, similar_addresses 
        FROM listings 
        WHERE similar_addresses IS NOT NULL AND similar_addresses != '' AND similar_addresses != '{}'
    """)
    
    results = cursor.fetchall()
    listings_with_similar = []
    
    for row in results:
        try:
            similar_addresses = json.loads(row['similar_addresses'])
            
            # Only include if there are actually similar addresses
            if similar_addresses:
                listings_with_similar.append({
                    'id': row['id'],
                    'title': row['title'],
                    'address': row['address'],
                    'duplicate_key': row['duplicate_key'],
                    'similar_addresses': similar_addresses
                })
        except json.JSONDecodeError:
            pass
    
    conn.close()
    return jsonify({
        'count': len(listings_with_similar),
        'listings': listings_with_similar
    })

@app.route('/api/address-similarity-test', methods=['POST'])
def api_address_similarity_test():
    """Test address similarity between two addresses."""
    data = request.json
    
    if not data or 'address1' not in data or 'address2' not in data:
        return jsonify({'error': 'Missing address parameters'}), 400
    
    address1 = data['address1']
    address2 = data['address2']
    
    # Import the compute_address_similarity function from scraper
    from scraper import compute_address_similarity, normalize_address
    
    # Calculate similarity
    similarity = compute_address_similarity(address1, address2)
    
    # Get normalized addresses
    normalized1 = normalize_address(address1)
    normalized2 = normalize_address(address2)
    
    return jsonify({
        'address1': address1,
        'address2': address2,
        'normalized1': normalized1,
        'normalized2': normalized2,
        'similarity': similarity,
        'is_duplicate': similarity >= 0.8  # Using the same threshold as in the code
    })

@app.route('/api/fix-database', methods=['POST'])
def fix_database():
    """Add missing columns to the recently_removed table."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Check if recently_removed table has post_date and listing_age columns
        columns = [column[1] for column in cursor.execute("PRAGMA table_info(recently_removed)").fetchall()]
        
        changes = []
        
        # Add missing columns to recently_removed if needed
        if 'post_date' not in columns:
            cursor.execute("ALTER TABLE recently_removed ADD COLUMN post_date TEXT")
            changes.append("Added missing column 'post_date' to recently_removed table")
        
        if 'listing_age' not in columns:
            cursor.execute("ALTER TABLE recently_removed ADD COLUMN listing_age TEXT")
            changes.append("Added missing column 'listing_age' to recently_removed table")
        
        conn.commit()
        conn.close()
        
        if not changes:
            return jsonify({'success': True, 'message': 'Database already has all required columns'})
        else:
            return jsonify({'success': True, 'message': 'Database fixed successfully', 'changes': changes})
    
    except Exception as e:
        app.logger.error(f"Error fixing database: {str(e)}")
        return jsonify({'success': False, 'error': str(e)})

if __name__ == '__main__':
    # Initialize the database if it doesn't exist
    if not os.path.exists(DB_PATH):
        print("Database not found. Creating new database...")
        init_db()
    else:
        print(f"Using existing database: {DB_PATH}")
        # Check and upgrade the database if needed
        check_and_upgrade_db()
    
    # Update the global listings count
    listings_count = get_listing_counts()
    
    # Start the app
    print("Starting server with WebSocket support enabled...")
    socketio.run(app, host='0.0.0.0', port=5001, debug=True)
