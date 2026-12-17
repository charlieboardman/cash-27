"""Report browsing and the extracted offline package."""
from zipfile import ZipFile

from test_bookkeeper import desk
from browser_helpers import expect


def test_bookkeeper_filters_sort_links_and_offline_package(desk, browser, serve, tmp_path):
    origin = serve(desk[0])
    context = browser.new_context(viewport={'width': 1440, 'height': 1000})
    errors = []
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        context.request.post(origin + '/api/login', data={'password':'test'})
        page.goto(origin + '/reports')
        page.locator('#report-fy').select_option('2027')
        page.locator('#view-bookkeeper').click()
        expect(page.locator('h1')).to_have_text('Expense report')
        expect(page.locator('.bk-group')).to_have_count(2)
        headers = page.locator('#bk-table thead th').all_text_contents()
        assert [h.strip().replace(' ↕', '') for h in headers] == ['Date', 'Payee/Vendor', 'Category', 'Class', 'Description', 'MXN', 'ER', 'USD', 'Calc USD', 'Documents']
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        calc = page.locator('td.bk-calc').first
        assert calc.evaluate('e => getComputedStyle(e).backgroundColor') == 'rgb(248, 249, 251)'
        page.emulate_media(color_scheme='dark')
        assert calc.evaluate('e => getComputedStyle(e).backgroundColor') == 'rgb(23, 25, 28)'
        assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == 'dark'
        page.emulate_media(color_scheme='light')
        page.locator('#bk-class').select_option('4.3')
        page.get_by_role('button', name='Español').click()
        expect(page.locator('h1')).to_have_text('Reporte de gastos')
        expect(page.locator('#bk-class')).to_have_value('4.3')
        assert page.evaluate('[...cashI18n.missing]') == []
        page.get_by_role('button', name='English').click()
        expect(page.locator('.bk-group:visible')).to_have_count(1)
        expect(page.locator('.bk-group:visible tr')).to_have_count(2)
        page.locator('#bk-reset').click()
        page.locator('#bk-search').fill('unattached')
        expect(page.locator('.bk-group:visible')).to_have_count(1)
        page.locator('#bk-reset').click()
        page.get_by_role('button', name='Calc USD').click()
        expect(page.locator('.bk-group').first).to_contain_text('Unattached purchase')
        document = page.get_by_role('link', name='FY27-0001-R1', exact=True)
        assert document.get_attribute('target') is None
        assert document.get_attribute('href').endswith('/FY27-0001-R1.pdf')
        document.click()
        expect(page.locator('.document-modal')).to_be_visible()
        expect(page.locator('.document-modal .page-viewer-image')).to_be_visible()
        page.locator('.document-modal-close').click()
        expect(page.locator('.document-modal')).not_to_be_visible()
        pdf = context.request.get(origin + document.get_attribute('href'))
        assert pdf.ok and pdf.headers['content-type'].startswith('application/pdf')
        assert pdf.headers['content-disposition'] == 'inline; filename=FY27-0001-R1.pdf'
        page.screenshot(path=str(tmp_path / 'bookkeeper.png'), full_page=True)
        with page.expect_download() as downloaded:
            page.locator('#bk-download').click()
        package = tmp_path / 'package.zip'
        downloaded.value.save_as(package)
        offline = tmp_path / 'offline'
        with ZipFile(package) as archive:
            archive.extractall(offline)
        page.goto((offline / 'index.html').as_uri())
        expect(page.locator('h1')).to_have_text('Expense report')
        expect(page.locator('#bk-download')).to_have_count(0)
        expect(page.locator('.bk-group')).to_have_count(2)
        page.locator('#bk-search').fill('Allocation')
        page.get_by_role('button', name='Español').click()
        expect(page.locator('#bk-summary')).to_contain_text('líneas de asignación')
        expect(page.locator('#bk-search')).to_have_value('Allocation')
        page.get_by_role('button', name='English').click()
        expect(page.locator('.bk-group:visible')).to_have_count(1)
        for href in page.locator('.bk-documents a').evaluate_all('(links) => links.map(a => a.getAttribute("href"))'):
            assert (offline / href).is_file()
        assert page.evaluate("document.fonts.check('500 14px Inter')")
        page.emulate_media(media='screen', color_scheme='dark')
        assert page.evaluate("getComputedStyle(document.body).backgroundColor") == 'rgb(18, 19, 21)'
        assert page.locator('td.bk-calc').first.evaluate('e => getComputedStyle(e).backgroundColor') == 'rgb(23, 25, 28)'
        page.emulate_media(media='print', color_scheme='dark')
        assert page.evaluate("getComputedStyle(document.body).backgroundColor") == 'rgb(244, 245, 247)'
        assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == 'light'
        assert not errors
    finally:
        context.close()
