"""
app.py - Backend Server for Music Bot 3D Website (by Minhaj Humayun Sifat)
Provides:
  - GET /              -> Serves index.html
  - GET /api/health    -> Health check endpoint
  - GET /api/search    -> Search songs (yt-dlp with iTunes/Deezer fallback so search never breaks on cloud IPs)
  - GET /api/stream    -> Extract direct audio stream URL via yt-dlp
  - GET /api/download  -> Download audio/MP3 via yt-dlp (if ffmpeg is installed)
"""

from flask import Flask, request, jsonify, send_file, after_this_request
from flask_cors import CORS
import yt_dlp
import requests
import os
import tempfile
import uuid
import shutil

app = Flask(__name__, static_folder='.', static_url_path='')
CORS(app)


@app.route('/')
def index():
    """Serve the 3D frontend website."""
    try:
        return app.send_static_file('index.html')
    except Exception as e:
        return jsonify({'error': f'Failed to load index.html: {str(e)}'}), 500


@app.route('/api/health')
def health():
    """Quick health & capability check."""
    return jsonify({
        'status': 'ok',
        'ffmpeg_available': shutil.which('ffmpeg') is not None
    })


def _search_itunes(query: str, limit: int = 12):
    """Fallback catalog search via iTunes Search API (reliable on Render free tier)."""
    try:
        resp = requests.get(
            'https://itunes.apple.com/search',
            params={
                'term': query,
                'media': 'music',
                'entity': 'song',
                'limit': limit,
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        results = []
        for item in data.get('results', []):
            artwork = item.get('artworkUrl100') or ''
            if artwork:
                artwork = artwork.replace('100x100', '300x300')
            results.append({
                'id': str(item.get('trackId', '')),
                'source': 'itunes',
                'title': item.get('trackName') or 'Unknown Title',
                'artist': item.get('artistName') or 'Unknown Artist',
                'duration': int(item.get('trackTimeMillis', 0) / 1000) if item.get('trackTimeMillis') else None,
                'artwork': artwork,
                'stream_url': item.get('previewUrl') or '',
                'is_full_song': False,
            })
        return results
    except Exception:
        return []


@app.route('/api/search')
def search_songs():
    """Search songs via yt-dlp first, with automatic iTunes fallback if cloud IP is blocked."""
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify({'results': [], 'source': 'none'})

    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'extract_flat': True,
        'skip_download': True,
        'socket_timeout': 10,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch10:{query} audio", download=False)
            results = []
            for entry in (info or {}).get('entries') or []:
                if not entry or not entry.get('id'):
                    continue
                thumbs = entry.get('thumbnails') or []
                artwork = thumbs[-1].get('url') if thumbs else f"https://img.youtube.com/vi/{entry.get('id')}/hqdefault.jpg"
                results.append({
                    'id': entry.get('id'),
                    'source': 'youtube',
                    'title': entry.get('title') or 'Unknown Title',
                    'artist': entry.get('uploader') or 'Unknown Artist',
                    'duration': entry.get('duration'),
                    'artwork': artwork,
                    'stream_url': '',
                    'is_full_song': True,
                })
            if results:
                return jsonify({'results': results, 'source': 'youtube'})
    except Exception:
        pass

    # Fallback when YouTube blocks Render datacenter IPs
    fallback_results = _search_itunes(query, limit=12)
    return jsonify({
        'results': fallback_results,
        'source': 'itunes_fallback',
        'note': 'YouTube search was restricted by cloud host; showing catalog results.'
    })


@app.route('/api/stream')
def stream_audio():
    """Extract direct audio stream URL for a YouTube video ID."""
    video_id = request.args.get('id', '').strip()
    if not video_id:
        return jsonify({'error': 'Missing video id'}), 400

    ydl_opts = {
        'format': 'bestaudio/best',
        'quiet': True,
        'no_warnings': True,
        'socket_timeout': 15,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
            audio_url = (info or {}).get('url')
            if not audio_url:
                return jsonify({'error': 'Stream blocked by YouTube on this server'}), 404
            return jsonify({'stream_url': audio_url, 'title': info.get('title')})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/download')
def download_mp3():
    """Download song as MP3 (requires ffmpeg) or audio fallback."""
    video_id = request.args.get('id', '').strip()
    title = request.args.get('title', 'song').strip()
    if not video_id:
        return jsonify({'error': 'Missing video id'}), 400

    safe_title = "".join(c for c in title if c.isalnum() or c in (' ', '-', '_')).strip() or 'song'
    temp_dir = tempfile.gettempdir()
    unique_id = str(uuid.uuid4())
    output_template = os.path.join(temp_dir, f"{unique_id}.%(ext)s")
    has_ffmpeg = shutil.which('ffmpeg') is not None

    ydl_opts = {
        'format': 'bestaudio/best',
        'outtmpl': output_template,
        'quiet': True,
        'no_warnings': True,
        'socket_timeout': 20,
    }
    if has_ffmpeg:
        ydl_opts['postprocessors'] = [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '192',
        }]

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([f"https://www.youtube.com/watch?v={video_id}"])

        target_file = None
        for fname in os.listdir(temp_dir):
            if fname.startswith(unique_id):
                target_file = os.path.join(temp_dir, fname)
                break

        if not target_file or not os.path.exists(target_file):
            return jsonify({'error': 'Download failed on server'}), 500

        ext = os.path.splitext(target_file)[1] or '.mp3'

        @after_this_request
        def cleanup(response):
            try:
                if os.path.exists(target_file):
                    os.remove(target_file)
            except Exception:
                pass
            return response

        return send_file(
            target_file,
            as_attachment=True,
            download_name=f"{safe_title}{ext}",
            mimetype='audio/mpeg' if ext == '.mp3' else 'application/octet-stream'
        )
    except Exception as e:
        return jsonify({'error': str(e)}), 500


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
