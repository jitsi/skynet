import asyncio
import threading

import pytest
from aiohttp import web

from skynet.modules.ttt.rag.web_crawler.recursive_url_loader import SkynetRecursiveUrlLoader

PDF_TEXT = 'PublicPdfContent'


def _make_pdf(text: str) -> bytes:
    """Build a minimal one-page PDF whose page shows `text`."""
    stream = f'BT /F1 12 Tf 72 720 Td ({text}) Tj ET'.encode()
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] '
        b'/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>',
        b'<< /Length %d >>\nstream\n' % len(stream) + stream + b'\nendstream',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    ]
    # The second line holds non-ASCII bytes, as in real PDFs, so the body is not valid UTF-8 text.
    out = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n'
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b'%d 0 obj\n' % i + obj + b'\nendobj\n'
    xref_offset = len(out)
    out += b'xref\n0 %d\n0000000000 65535 f \n' % (len(objects) + 1)
    for offset in offsets:
        out += b'%010d 00000 n \n' % offset
    out += b'trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n' % (len(objects) + 1, xref_offset)
    return out


@pytest.fixture
def server():
    """A site that serves a PDF on the first request and redirects to /internal on every later one.

    It runs in its own thread and event loop, so a blocking HTTP call in the crawler cannot stall it.
    """
    hits = {'pdf': 0, 'dropped': 0, 'internal': 0}
    pdf = _make_pdf(PDF_TEXT)

    async def pdf_then_redirect(request):
        hits['pdf'] += 1
        if hits['pdf'] == 1:
            return web.Response(body=pdf, content_type='application/pdf')
        raise web.HTTPFound('/internal')

    async def dropped_then_redirect(request):
        hits['dropped'] += 1
        if hits['dropped'] == 1:
            # Send the PDF headers, then close the connection before the body.
            response = web.StreamResponse(headers={'Content-Type': 'application/pdf', 'Content-Length': '1000'})
            await response.prepare(request)
            request.transport.close()
            return response
        raise web.HTTPFound('/internal')

    async def internal(request):
        hits['internal'] += 1
        return web.Response(body=_make_pdf('InternalSecret'), content_type='application/pdf')

    app = web.Application()
    app.router.add_get('/pdf', pdf_then_redirect)
    app.router.add_get('/dropped', dropped_then_redirect)
    app.router.add_get('/internal', internal)

    loop = asyncio.new_event_loop()
    runner = web.AppRunner(app)

    async def start():
        await runner.setup()
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        return runner.addresses[0][1]

    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    port = asyncio.run_coroutine_threadsafe(start(), loop).result(timeout=10)

    yield f'http://127.0.0.1:{port}', hits

    asyncio.run_coroutine_threadsafe(runner.cleanup(), loop).result(timeout=10)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=10)
    loop.close()


async def _crawl(url: str):
    loader = SkynetRecursiveUrlLoader(url=url, extractor=lambda text: text, max_depth=1, use_async=True, timeout=30)
    return await loader._async_get_child_links_recursive(url, set())


@pytest.mark.asyncio
async def test_pdf_is_parsed_from_the_validated_response_without_refetching(server):
    base_url, hits = server

    documents = await _crawl(f'{base_url}/pdf')

    assert hits == {'pdf': 1, 'dropped': 0, 'internal': 0}
    assert len(documents) == 1
    assert PDF_TEXT in documents[0].page_content
    assert 'InternalSecret' not in documents[0].page_content


@pytest.mark.asyncio
async def test_pdf_with_dropped_body_is_skipped_without_refetching(server):
    base_url, hits = server

    documents = await _crawl(f'{base_url}/dropped')

    assert hits == {'pdf': 0, 'dropped': 1, 'internal': 0}
    assert documents == []
