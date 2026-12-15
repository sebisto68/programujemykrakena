#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Update Dashboard Domain from nathub.pl to nathub.nl
Downloads HTML from FTP, updates domain references, and uploads back
"""

import os
import sys
from ftplib import FTP
from dotenv import load_dotenv
import re

# Load .env
script_dir = os.path.dirname(os.path.abspath(__file__))
env_path = os.path.join(script_dir, '.env')
load_dotenv(dotenv_path=env_path, override=True)

def update_dashboard_domain():
    """Download HTML, update domain, and upload back"""
    
    print("=" * 60)
    print("DASHBOARD DOMAIN UPDATE - nathub.pl → nathub.nl")
    print("=" * 60)
    print()
    
    # Get FTP credentials
    host = os.getenv("FTP_HOST", "")
    port = int(os.getenv("FTP_PORT", "21"))
    user = os.getenv("FTP_USER", "")
    password = os.getenv("FTP_PASSWORD", "")
    remote_dir = os.getenv("DASHBOARD_REMOTE_DIR", "/")
    
    if not host or not user or not password:
        print("❌ ERROR: FTP credentials not found in .env file!")
        return False
    
    try:
        print("🔌 Connecting to FTP server...")
        ftp = FTP()
        ftp.connect(host, port, timeout=30)
        ftp.login(user, password)
        ftp.set_pasv(True)
        print(f"✅ Connected and logged in")
        
        if remote_dir and remote_dir != "/":
            ftp.cwd(remote_dir)
        
        # List files
        print("\n📂 Listing HTML files on server...")
        files = []
        ftp.retrlines('NLST', files.append)
        html_files = [f for f in files if f.endswith('.html') or f.endswith('.htm')]
        
        if not html_files:
            print("⚠️  No HTML files found on server")
            print("   Looking for: index.html, dashboard.html, etc.")
            print(f"   Files found: {files[:10]}")
            ftp.quit()
            return False
        
        print(f"✅ Found {len(html_files)} HTML file(s): {html_files}")
        
        updated_count = 0
        
        for html_file in html_files:
            print(f"\n📄 Processing: {html_file}")
            
            # Download file
            print(f"   📥 Downloading...")
            content_lines = []
            ftp.retrlines(f'RETR {html_file}', content_lines.append)
            original_content = '\n'.join(content_lines)
            
            # Check if file contains old domain
            if 'nathub.pl' not in original_content:
                print(f"   ℹ️  No references to nathub.pl found - skipping")
                continue
            
            # Count occurrences
            old_domain_count = original_content.count('nathub.pl')
            print(f"   🔍 Found {old_domain_count} reference(s) to nathub.pl")
            
            # Update domain
            updated_content = original_content.replace('nathub.pl', 'nathub.nl')
            
            # Also update http to https if needed
            updated_content = updated_content.replace('http://www.nathub.nl', 'https://www.nathub.nl')
            updated_content = updated_content.replace('http://nathub.nl', 'https://nathub.nl')
            
            # Verify changes
            new_domain_count = updated_content.count('nathub.nl')
            print(f"   ✅ Updated to {new_domain_count} reference(s) to nathub.nl")
            
            # Create backup filename
            backup_file = html_file.replace('.html', '_backup_old.html').replace('.htm', '_backup_old.htm')
            
            # Upload backup
            print(f"   💾 Creating backup: {backup_file}")
            from io import BytesIO
            ftp.storbinary(f'STOR {backup_file}', BytesIO(original_content.encode('utf-8')))
            
            # Upload updated file
            print(f"   📤 Uploading updated file...")
            ftp.storbinary(f'STOR {html_file}', BytesIO(updated_content.encode('utf-8')))
            print(f"   ✅ {html_file} updated successfully!")
            
            updated_count += 1
        
        ftp.quit()
        print("\n" + "=" * 60)
        print(f"✅ UPDATE COMPLETE!")
        print("=" * 60)
        print(f"📊 Updated {updated_count} file(s)")
        print(f"🌐 Dashboard now uses: https://www.nathub.nl")
        print(f"💾 Backups created with '_backup_old' suffix")
        print()
        print("Next steps:")
        print("1. Visit: https://www.nathub.nl")
        print("2. Press F5 to refresh (clear cache)")
        print("3. Check F12 console - should see nathub.nl requests")
        print("4. Run: python live_dashboard_runner.py")
        
        return True
        
    except Exception as e:
        print()
        print("=" * 60)
        print("❌ UPDATE FAILED!")
        print("=" * 60)
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    success = update_dashboard_domain()
    sys.exit(0 if success else 1)
