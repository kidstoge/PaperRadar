# Third-Party Notices

## WechRss

The WeChat Reading QR login flow and mobile article-list protocol implementation in
`radar/weread.py` are adapted from the open-source project WechRss:

- Project: https://github.com/johamwon/wechrss
- Used as reference for the QR ticket/polling/exchange protocol and credential refresh.

MIT License

Copyright (c) 2026 WeRSS contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## Public RSS feeds

Public WeChat article RSS feeds from Wechat2RSS (and the BestBlogs mirror) are
consumed as external feeds; their content remains the property of the original
authors and publishers.

The searchable public-RSS account catalog in `config/public_account_catalog.json`
is derived from the BestBlogs public OPML:
https://github.com/ginobefun/BestBlogs (see that repository for its license and
terms). It contains account names and public Wechat2RSS feed URLs only.

## PDF.js

The integrated PDF reader uses PDF.js 3.11.174 (Apache-2.0), vendored under
`static/pdfjs/`. The upstream license is included at
`static/pdfjs/LICENSE`. Project: https://github.com/mozilla/pdf.js
