import unittest
from fresh_web import public_landing,register_public_routes,card,image_type,password_hash,MAX_THUMB,NOTICE,catalogue_selections,catalogue_filter_form,versions_panel,access_popup,youtube_cards,YoutubeMusic
from mongo_catalog import file_id

class WebTests(unittest.TestCase):
    def test_escaping_and_thumbnail(self):
        ident=file_id("sample")
        result=card({"_id":ident,"name":"<script>alert(1)</script>","access":"vip","thumbnail_file_id":"private-thumb-id","file_id":"private-media-id"},"example_bot")
        self.assertIn("&lt;script&gt;",result)
        self.assertIn(f"/cinema/thumb/{ident}",result)
        self.assertIn(f"?start=f_{ident}",result)
        self.assertNotIn("private-thumb-id",result)
        self.assertNotIn("private-media-id",result)
    def test_missing_thumbnail(self):
        result=card({"_id":file_id("sample"),"name":"Title"},"example_bot")
        self.assertNotIn("<img",result)
    def test_image_validation(self):
        self.assertEqual(image_type(b"\xff\xd8\xff"+b"x"),"image/jpeg")
        self.assertIsNone(image_type(b"<svg>"))
        self.assertIsNone(image_type(b"\xff\xd8\xff"+b"x"*MAX_THUMB))
    def test_hash(self):
        self.assertNotEqual(password_hash("secret1234","0"*32),password_hash("secret1234","1"*32))
        self.assertEqual(password_hash("secret1234","0"*32),password_hash("secret1234","0"*32))
    def test_catalogue_filters(self):
        filters=catalogue_selections({"language":"hindi","quality":"720p","season":"bad"})
        self.assertEqual(filters,{"language":"hindi","quality":"720p"})
        html=catalogue_filter_form("<demo>","latest",filters)
        self.assertIn('value="hindi" selected',html)
        self.assertIn('value="720p" selected',html)
        self.assertIn('&lt;demo&gt;',html)
    def test_version_controls(self):
        doc={"_id":123,"name":"Demo 2025 720p Hindi.mp4"}
        variants=[{"_id":124,"name":"Demo 2025 1080p English.mp4"}]
        html=versions_panel(doc,variants)
        for label in ("Language","Quality","720p","1080p","Hindi","English","/cinema/details/123","/cinema/details/124"):
            self.assertIn(label,html)

    def test_access_popup_only_for_active_grants(self):
        self.assertEqual(access_popup("member",{"vip_expiry":99,"verified_until":100},at=100),"")
        verified=access_popup("member",{"verified_until":500},at=100)
        self.assertIn("Verification Successful",verified)
        self.assertIn('data-expiry="500"',verified)
        self.assertIn("6000",verified)
        vip=access_popup("member",{"vip_expiry":600,"verified_until":500},at=100)
        self.assertIn("VIP Activated Successfully",vip)
        self.assertNotIn("Verification Successful",vip)
        self.assertNotIn("member",vip.replace("membership",""))
        self.assertNotEqual(vip,access_popup("another",{"vip_expiry":600},at=100))

    def test_youtube_metadata_cards_escape_and_validate(self):
        payload={"items":[{"id":{"videoId":"aBcDeFg1234"},"snippet":{"title":"Song &amp; &lt;demo&gt;","channelTitle":"Artist"}},{"id":{"videoId":"invalid/id"},"snippet":{"title":"invalid","channelTitle":"Artist"}}]}
        result=youtube_cards(payload,True)
        self.assertIn("https://www.youtube.com/watch?v=aBcDeFg1234",result)
        self.assertIn("Song &amp; &lt;demo&gt;",result)
        self.assertNotIn("invalid/id",result)
        self.assertNotIn("<audio",result)
        self.assertNotIn("<iframe",result)
        self.assertIn('class="button youtube-play"',result)
        self.assertIn('data-video="aBcDeFg1234"',result)
        item={"id":"aBcDeFg1234","snippet":{"title":"Example","channelTitle":"Artist"},"status":{"embeddable":False}}
        self.assertNotIn("youtube-play",youtube_cards({"items":[item]},False))
        item["status"]["embeddable"]=True
        self.assertIn("youtube-play",youtube_cards({"items":[item]},False))

    def test_notice(self):
        self.assertIn("new username",NOTICE)

if __name__=="__main__":unittest.main()


class PublicSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_home_sitemap_robots(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        app=web.Application()
        register_public_routes(app,"https://example.org","https://example.org/app.apk")
        async with TestClient(TestServer(app)) as client:
            page=await client.get("/")
            self.assertEqual(page.status,200)
            content=await page.text()
            self.assertIn("JK Cinema Club | JK Cinema App",content)
            self.assertIn('rel="canonical" href="https://example.org/"',content)
            self.assertIn('"@type": "WebSite"',content)
            self.assertIn('href="/cinema"',content)
            sitemap=await client.get("/sitemap.xml")
            self.assertEqual(sitemap.status,200)
            self.assertIn("<loc>https://example.org/</loc>",await sitemap.text())
            robots=await client.get("/robots.txt")
            self.assertIn("Sitemap: https://example.org/sitemap.xml",await robots.text())
