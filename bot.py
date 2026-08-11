import os,re,sqlite3,asyncio,time,requests
from dotenv import load_dotenv
from groq import Groq
from pypdf import PdfReader
from telegram import Update
from telegram.ext import Application,CommandHandler,MessageHandler,ContextTypes,filters
from telegram.request import HTTPXRequest

load_dotenv()
TELEGRAM_TOKEN=os.getenv('TELEGRAM_BOT_TOKEN')
GROQ_API_KEY=os.getenv('GROQ_API_KEY')
TWELVE_DATA_API_KEY=os.getenv('TWELVE_DATA_API_KEY')
if not TELEGRAM_TOKEN: raise ValueError('TELEGRAM_BOT_TOKEN is missing in .env')
if not GROQ_API_KEY: raise ValueError('GROQ_API_KEY is missing in .env')
MODEL_NAME='llama-3.3-70b-versatile'; groq_client=Groq(api_key=GROQ_API_KEY); DB_NAME='atlas_memory.db'
# HDFC Top 100 Fund was renamed HDFC Large Cap Fund. AMFI code 119018 is Direct Growth.
HDFC_TOP_100_CODE='119018'
US_SYMBOLS={'AAPL','MSFT','GOOGL','AMZN','TSLA','NVDA','META','NFLX'}
COMPANY_SYMBOLS={'APPLE':'AAPL','MICROSOFT':'MSFT','GOOGLE':'GOOGL','ALPHABET':'GOOGL','AMAZON':'AMZN','TESLA':'TSLA','NVIDIA':'NVDA','META':'META','FACEBOOK':'META','NETFLIX':'NFLX','TCS':'TCS','TATA CONSULTANCY SERVICES':'TCS','RELIANCE':'RELIANCE','RELIANCE INDUSTRIES':'RELIANCE','INFOSYS':'INFY','INFY':'INFY','HDFC':'HDFCBANK','HDFC BANK':'HDFCBANK','ICICI':'ICICIBANK','ICICI BANK':'ICICIBANK','SBI':'SBIN','STATE BANK OF INDIA':'SBIN','WIPRO':'WIPRO','HCL':'HCLTECH','HCLTECH':'HCLTECH','ITC':'ITC','BHARTI AIRTEL':'BHARTIARTL','AIRTEL':'BHARTIARTL','LT':'LT','LARSEN':'LT','HINDUNILVR':'HINDUNILVR','HINDUSTAN UNILEVER':'HINDUNILVR','KOTAKBANK':'KOTAKBANK','KOTAK':'KOTAKBANK','AXISBANK':'AXISBANK','AXIS BANK':'AXISBANK','MARUTI':'MARUTI','BAJFINANCE':'BAJFINANCE','BAJAJ FINANCE':'BAJFINANCE','ADANIENT':'ADANIENT','ADANI ENTERPRISES':'ADANIENT','ADANIPORTS':'ADANIPORTS','ADANI PORTS':'ADANIPORTS'}
INDIAN_NSE_SYMBOLS=set(COMPANY_SYMBOLS.values())-US_SYMBOLS
SESSION=requests.Session(); SESSION.headers.update({'User-Agent':'Mozilla/5.0'})

def http_get(url,**kwargs): kwargs.setdefault('timeout',25); return SESSION.get(url,**kwargs)

def db():
 c=sqlite3.connect(DB_NAME); c.execute('PRAGMA foreign_keys=ON'); return c

def init_database():
 c=db(); c.execute('''CREATE TABLE IF NOT EXISTS conversations(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id TEXT,role TEXT,message TEXT,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)'''); c.execute('''CREATE TABLE IF NOT EXISTS user_preferences(user_id TEXT PRIMARY KEY,name TEXT,role TEXT,financial_interests TEXT,followed_companies TEXT,followed_sectors TEXT,monitoring_topics TEXT,insight_preferences TEXT,briefing_preference TEXT,custom_alerts TEXT,onboarding_completed INTEGER DEFAULT 0,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)'''); c.execute('''CREATE TABLE IF NOT EXISTS watchlist(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id TEXT,symbol TEXT,company_name TEXT,enabled INTEGER DEFAULT 1,last_price REAL,last_checked_at TIMESTAMP,created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)'''); c.commit(); c.close()

def save_message(uid,role,msg):
 c=db(); c.execute('INSERT INTO conversations(user_id,role,message) VALUES(?,?,?)',(str(uid),role,msg)); c.commit(); c.close()

def history(uid,n=10):
 c=db(); r=c.execute('SELECT role,message FROM conversations WHERE user_id=? ORDER BY id DESC LIMIT ?',(str(uid),n)).fetchall(); c.close(); r.reverse(); return r

def prefs(uid):
 c=db(); c.execute('INSERT OR IGNORE INTO user_preferences(user_id) VALUES(?)',(str(uid),)); c.commit(); r=c.execute('SELECT user_id,name,role,financial_interests,followed_companies,followed_sectors,monitoring_topics,insight_preferences,briefing_preference,custom_alerts,onboarding_completed FROM user_preferences WHERE user_id=?',(str(uid),)).fetchone(); c.close(); keys=['user_id','name','role','financial_interests','followed_companies','followed_sectors','monitoring_topics','insight_preferences','briefing_preference','custom_alerts','onboarding_completed']; return dict(zip(keys,r))

def update_prefs(uid,**fields):
 allowed={'name','role','financial_interests','followed_companies','followed_sectors','monitoring_topics','insight_preferences','briefing_preference','custom_alerts','onboarding_completed'}; fields={k:v for k,v in fields.items() if k in allowed};
 if not fields:return
 c=db(); parts=[]; vals=[]
 for k,v in fields.items(): parts.append(k+'=?'); vals.append(v)
 parts.append('updated_at=CURRENT_TIMESTAMP'); vals.append(str(uid)); c.execute(f"UPDATE user_preferences SET {','.join(parts)} WHERE user_id=?",vals); c.commit(); c.close()

def normalize(s): return re.sub(r'\s+',' ',str(s or '').upper().replace('-',' ')).strip()

def is_hdfc_name(name):
 n=normalize(name); return (('HDFC LARGE CAP FUND' in n) or ('HDFC TOP 100 FUND' in n)) and 'DIRECT' in n and 'GROWTH' in n

def parse_amfi(text):
 for line in text.splitlines():
  p=[x.strip() for x in line.strip().split(';')]
  if len(p)>=6 and p[0]==HDFC_TOP_100_CODE: return {'scheme_code':p[0],'isin1':p[1],'isin2':p[2],'scheme_name':p[3],'nav':p[4],'date':p[5],'source':'AMFI'}
 return None

def amfi_nav():
 last=None
 for attempt in range(1,4):
  for url in ['https://www.amfiindia.com/spages/NAVAll.txt','https://portal.amfiindia.com/spages/NAVAll.txt']:
   try:
    print(f'AMFI NAV request attempt {attempt}/3: {url}'); r=http_get(url); r.raise_for_status(); d=parse_amfi(r.text)
    if not d: raise Exception(f'Scheme code {HDFC_TOP_100_CODE} not found in AMFI data.')
    print(f"AMFI code {HDFC_TOP_100_CODE} returned: {d['scheme_name']}")
    if not is_hdfc_name(d['scheme_name']): raise Exception(f"AMFI returned unexpected scheme: {d['scheme_name']}")
    return d
   except Exception as e: last=e; print(f'AMFI lookup failed: {e!r}')
  time.sleep(1)
 raise last or Exception('AMFI unavailable')

def mfapi_nav():
 last=None; url=f'https://api.mfapi.in/mf/{HDFC_TOP_100_CODE}'
 for attempt in range(1,4):
  try:
   print(f'MFAPI request attempt {attempt}/3: {url}'); r=http_get(url); r.raise_for_status(); d=r.json(); meta=d.get('meta',{}); rows=d.get('data',[])
   if not rows: raise Exception('MFAPI returned no NAV data.')
   name=meta.get('scheme_name',''); print(f'MFAPI code {HDFC_TOP_100_CODE} returned: {name}')
   # Accept the current renamed scheme as the same fund.
   if not is_hdfc_name(name): raise Exception(f'MFAPI returned unexpected scheme: {name}')
   x=rows[0]; return {'scheme_code':HDFC_TOP_100_CODE,'scheme_name':name,'fund_house':meta.get('fund_house'),'scheme_category':meta.get('scheme_category'),'nav':x.get('nav'),'date':x.get('date'),'source':'MFAPI'}
  except Exception as e: last=e; print(f'MFAPI lookup attempt {attempt} failed: {e!r}')
  time.sleep(1)
 raise last or Exception('MFAPI unavailable')

def hdfc_nav():
 print('========================================'); print('Fetching HDFC Top 100 / HDFC Large Cap NAV'); print(f'Scheme Code: {HDFC_TOP_100_CODE}'); print('========================================')
 try:return amfi_nav()
 except Exception as e: print(f'AMFI HDFC lookup failed: {e!r}')
 try:return mfapi_nav()
 except Exception as e: print(f'MFAPI HDFC lookup failed: {e!r}')
 return None

def yahoo(symbol,suffix):
 s=symbol.upper(); url=f'https://query1.finance.yahoo.com/v8/finance/chart/{s}{suffix}'; r=http_get(url,params={'range':'1d','interval':'1d'}); r.raise_for_status(); result=r.json().get('chart',{}).get('result');
 if not result: raise Exception(f'No Yahoo data for {s}{suffix}')
 m=result[0].get('meta',{}); price=m.get('regularMarketPrice') or m.get('previousClose'); prev=m.get('previousClose') or price
 if price is None: raise Exception(f'No price for {s}')
 price=float(price); prev=float(prev); ch=price-prev; pct=ch/prev*100 if prev else 0
 return {'symbol':s,'name':m.get('longName') or m.get('shortName') or s,'exchange':m.get('exchange','NSE' if suffix=='.NS' else 'NASDAQ'),'currency':m.get('currency','INR' if suffix=='.NS' else 'USD'),'close':str(price),'previous_close':str(prev),'change':str(round(ch,4)),'percent_change':str(round(pct,4)),'open':m.get('regularMarketOpen'),'high':m.get('regularMarketDayHigh'),'low':m.get('regularMarketDayLow'),'fifty_two_week':{'low':m.get('fiftyTwoWeekLow'),'high':m.get('fiftyTwoWeekHigh')}}

def twelve(symbol,exchange=None):
 if not TWELVE_DATA_API_KEY: raise Exception('Twelve Data API key is not configured.')
 p={'symbol':symbol.upper(),'apikey':TWELVE_DATA_API_KEY};
 if exchange:p['exchange']=exchange
 r=http_get('https://api.twelvedata.com/quote',params=p)
 if r.status_code==404: raise Exception('Twelve Data quote endpoint returned 404.')
 r.raise_for_status(); d=r.json();
 if d.get('status')=='error':raise Exception(d.get('message','Twelve Data error'))
 return d

def quote(symbol):
 s=symbol.upper()
 if s in INDIAN_NSE_SYMBOLS:
  try: print(f'Using Yahoo Finance NSE for: {s}'); return yahoo(s,'.NS')
  except Exception as e: print(f'Yahoo NSE failed: {e!r}')
  try: print(f'Using Twelve Data NSE for: {s}'); return twelve(s,'NSE')
  except Exception as e: print(f'Twelve Data NSE failed: {e!r}')
  raise Exception(f'Unable to retrieve Indian stock {s}')
 if s in US_SYMBOLS:
  try: print(f'Using Yahoo Finance US for: {s}'); return yahoo(s,'')
  except Exception as e: print(f'Yahoo US failed: {e!r}')
  try: print(f'Using Twelve Data US for: {s}'); return twelve(s)
  except Exception as e: print(f'Twelve Data US failed: {e!r}')
  raise Exception(f'Unable to retrieve US stock {s}')
 try:return yahoo(s,'.NS')
 except Exception:
  return twelve(s)

def symbol_for(name):
 n=name.strip().upper();
 if n in COMPANY_SYMBOLS:return COMPANY_SYMBOLS[n]
 if n in COMPANY_SYMBOLS.values():return n
 return None

def stock_from_message(msg):
 u=msg.upper()
 if 'ABOUT ME' in u or 'WHO AM I' in u:return None
 for pat in [r'\b([A-Z]{1,10})\s+PRICE\b',r'\bPRICE\s+OF\s+([A-Z]{1,10})\b',r'\bSTOCK\s+PRICE\s+OF\s+([A-Z]{1,10})\b']:
  m=re.search(pat,u)
  if m and (m.group(1) in COMPANY_SYMBOLS or m.group(1) in COMPANY_SYMBOLS.values()):return COMPANY_SYMBOLS.get(m.group(1),m.group(1))
 for n,s in sorted(COMPANY_SYMBOLS.items(),key=lambda x:len(x[0]),reverse=True):
  if re.search(rf'\b{re.escape(n)}\b',u):return s
 return None

def watch_action(text):
 u=text.strip().upper()
 if u in {'WATCHLIST','MY WATCHLIST','SHOW WATCHLIST','SHOW MY WATCHLIST'}:return 'show',None
 for pat,a in [(r'^ADD\s+(.+)$','add'),(r'^FOLLOW\s+(.+)$','add'),(r'^TRACK\s+(.+)$','add'),(r'^WATCH\s+(.+)$','add'),(r'^MONITOR\s+(.+)$','add'),(r'^REMOVE\s+(.+)$','remove'),(r'^DELETE\s+(.+)$','remove'),(r'^UNFOLLOW\s+(.+)$','remove'),(r'^UNWATCH\s+(.+)$','remove')]:
  m=re.match(pat,text.strip(),re.I)
  if m:return a,re.sub(r'\s+TO\s+(MY\s+)?WATCHLIST$','',m.group(1).strip(),flags=re.I)
 return None,None

def add_watch(uid,symbol,name):
 c=db(); r=c.execute('SELECT id FROM watchlist WHERE user_id=? AND symbol=?',(str(uid),symbol)).fetchone()
 if r:c.execute('UPDATE watchlist SET company_name=?,enabled=1 WHERE id=?',(name,r[0])); a='updated'
 else:c.execute('INSERT INTO watchlist(user_id,symbol,company_name,enabled) VALUES(?,?,?,1)',(str(uid),symbol,name)); a='added'
 c.commit(); c.close(); return a

def remove_watch(uid,symbol):
 c=db(); x=c.execute('DELETE FROM watchlist WHERE user_id=? AND symbol=?',(str(uid),symbol)).rowcount; c.commit(); c.close(); return x>0

def get_watch(uid):
 c=db(); r=c.execute('SELECT symbol,company_name,enabled,last_price FROM watchlist WHERE user_id=? ORDER BY id',(str(uid),)).fetchall(); c.close(); return r

def all_watch():
 c=db(); r=c.execute('SELECT id,user_id,symbol,company_name,last_price FROM watchlist WHERE enabled=1').fetchall(); c.close(); return r

def set_price(i,p):
 c=db(); c.execute('UPDATE watchlist SET last_price=?,last_checked_at=CURRENT_TIMESTAMP WHERE id=?',(p,i)); c.commit(); c.close()

ONBOARD=[('name','Welcome to Atlas! 👋\n\nWhat should I call you?\n\nType skip to skip.'),('role','What best describes your role?\n\nExample: Investor, Analyst, Student.\n\nType skip to skip.'),('financial_interests','What financial topics interest you most?\n\nExample: stocks, mutual funds, SIPs.\n\nType skip to skip.'),('followed_companies','Which companies or stocks do you follow?\n\nExample: TCS, Reliance, Apple.\n\nType skip if none.'),('followed_sectors','Which sectors or markets do you follow?\n\nExample: IT, banking, pharma.\n\nType skip if none.'),('monitoring_topics','What would you like Atlas to monitor?\n\nExample: earnings, filings, price moves.\n\nType skip if none.'),('insight_preferences','What type of insights are most useful?\n\nExample: news, earnings, ratings.\n\nType skip if none.'),('briefing_preference','When would you prefer a daily briefing?\n\nExample: morning, evening, 8 AM.\n\nType skip if none.'),('custom_alerts','Any custom alerts to track?\n\nExample: stock moving more than 5%.\n\nType skip if none.')]

def pdf_chunks(pages, size=2500, overlap=500):
    """Create overlapping searchable chunks from extracted PDF text."""
    out = []

    for p in pages:
        text_value = re.sub(r'\s+', ' ', str(p.get('text') or '')).strip()

        if not text_value:
            continue

        start = 0

        while start < len(text_value):
            end = min(start + size, len(text_value))
            chunk = text_value[start:end].strip()

            if chunk:
                out.append({'page': p['page'], 'text': chunk})

            if end >= len(text_value):
                break

            start = max(0, end - overlap)

    return out


PDF_STOPWORDS = {
    'the', 'and', 'for', 'are', 'was', 'were', 'with', 'from',
    'this', 'that', 'what', 'which', 'when', 'where', 'who',
    'how', 'why', 'does', 'did', 'about', 'tell', 'give',
    'please', 'can', 'you', 'me', 'is', 'in', 'of', 'to',
    'a', 'an', 'on', 'as', 'at', 'by', 'it', 'its', 'be',
    'or', 'we', 'i', 'my', 'your', 'our', 'their', 'document',
    'pdf'
}


def pdf_tokens(value):
    words = re.findall(r'[a-zA-Z0-9]+', str(value or '').lower())
    return [
        word for word in words
        if len(word) >= 2 and word not in PDF_STOPWORDS
    ]


def pdf_score(question, chunk_text):
    """Score a PDF chunk using exact and partial word matching."""
    q_tokens = pdf_tokens(question)
    c_tokens = pdf_tokens(chunk_text)

    if not q_tokens or not c_tokens:
        return 0.0

    c_set = set(c_tokens)

    exact = sum(1 for token in q_tokens if token in c_set)

    partial = 0
    for token in q_tokens:
        if token in c_set or len(token) < 5:
            continue

        if any(
            len(candidate) >= 5
            and (token in candidate or candidate in token)
            for candidate in c_set
        ):
            partial += 1

    return exact * 3 + partial


def build_pdf_context(question, chunks, max_chunks=8):
    """
    Retrieve relevant chunks.

    If lexical matching gives zero results, use fallback chunks instead
    of incorrectly declaring that the answer is unavailable.
    """
    ranked = [
        (pdf_score(question, chunk['text']), chunk)
        for chunk in chunks
    ]

    ranked.sort(key=lambda item: item[0], reverse=True)

    selected = [
        chunk for score, chunk in ranked if score > 0
    ][:max_chunks]

    if not selected:
        selected = [chunk for _, chunk in ranked[:max_chunks]]

    return "\n\n".join(
        f"[Page {chunk['page']}]\n{chunk['text']}"
        for chunk in selected
    )


pdfs = {}


async def pdf_answer(update, uid, msg):
    """Answer unlimited questions from the user's latest PDF."""
    if uid not in pdfs:
        return False

    chunks = pdfs[uid].get('chunks', [])

    if not chunks:
        await update.message.reply_text(
            "I couldn't extract readable text from this PDF. "
            "If it is a scanned/image-only PDF, please upload a "
            "text-based PDF."
        )
        return True

    context = build_pdf_context(msg, chunks, max_chunks=8)

    if not context:
        await update.message.reply_text(
            "I couldn't find readable content in the uploaded document."
        )
        return True

    try:
        system_prompt = """
You are Atlas PDF Research Assistant.

Answer the user's question using ONLY the supplied PDF context.

Rules:
1. Do not invent information.
2. Do not use outside/general knowledge.
3. If the answer is present, answer directly and clearly.
4. Different wording between the question and PDF is allowed.
5. If the answer is not present in the supplied context, say exactly:
   "This information is not available in the uploaded document."
6. When possible, mention the relevant page number.
"""

        user_prompt = f"""
PDF CONTEXT:
{context}

QUESTION:
{msg}

Answer from the PDF context only.
"""

        response = await asyncio.to_thread(
            groq_client.chat.completions.create,
            model=MODEL_NAME,
            messages=[
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': user_prompt}
            ],
            temperature=0.0,
            max_tokens=1200
        )

        answer = (
            response.choices[0].message.content.strip()
            if response.choices and response.choices[0].message.content
            else "No answer available from the document."
        )

        await update.message.reply_text(answer)
        save_message(uid, 'assistant', answer)
        return True

    except Exception as e:
        print(f'PDF AI error: {e!r}')
        await update.message.reply_text(
            "I couldn't answer from the uploaded PDF right now."
        )
        return True


async def handle_document(update, context):
    uid = update.effective_user.id
    doc = update.message.document
    name = doc.file_name or 'document.pdf'

    if not name.lower().endswith('.pdf'):
        await update.message.reply_text('Please upload a PDF file.')
        return

    try:
        await update.message.reply_text(
            '📄 PDF received.\nReading the document...'
        )

        file_obj = await context.bot.get_file(doc.file_id)

        os.makedirs('documents', exist_ok=True)

        safe_name = re.sub(r'[^A-Za-z0-9._-]', '_', name)
        path = os.path.join('documents', f'{uid}_{safe_name}')

        await file_obj.download_to_drive(path)

        reader = PdfReader(path)
        pages = []

        for page_number, page in enumerate(reader.pages, start=1):
            try:
                extracted = page.extract_text() or ''
            except Exception as page_error:
                print(
                    f'PDF page extraction failed '
                    f'page={page_number}: {page_error!r}'
                )
                extracted = ''

            extracted = re.sub(r'\s+', ' ', extracted).strip()

            if extracted:
                pages.append({
                    'page': page_number,
                    'text': extracted
                })

        chunks = pdf_chunks(pages)

        # Keep the latest PDF available for unlimited questions.
        pdfs[uid] = {
            'file_name': name,
            'pages': pages,
            'chunks': chunks
        }

        if not pages or not chunks:
            await update.message.reply_text(
                f'⚠️ PDF uploaded: {name}\n\n'
                'I could not extract text from this PDF.\n'
                'It may be a scanned/image-only PDF. '
                'Please upload a text-based PDF.'
            )
            return

        await update.message.reply_text(
            f'✅ PDF processed successfully!\n\n'
            f'📄 {name}\n'
            f'📑 Pages with text: {len(pages)}\n'
            f'📚 Sections: {len(chunks)}\n\n'
            'Now ask me any number of questions about the PDF.'
        )

    except Exception as e:
        print(f'PDF error: {e!r}')
        await update.message.reply_text(
            "Sorry, I couldn't process this PDF."
        )

async def start(update,context):
 uid=update.effective_user.id; p=prefs(uid)
 if not p.get('onboarding_completed'):
  context.user_data['onboarding_step']=0; await update.message.reply_text("Hello! 👋\n\nI'm Atlas, your AI Financial Assistant.\n\nI'll ask a few short questions to personalize your experience."); await update.message.reply_text(ONBOARD[0][1]); return
 await update.message.reply_text(f"Welcome back, {p.get('name') or 'there'}! 👋\n\nExamples:\n• TCS price\n• HDFC Top 100 NAV\n• Add TCS to my watchlist\n• Show my watchlist\n• What do you know about me?")

async def handle_watch(update,context):
 action,company=watch_action(update.message.text)
 if not action:return False
 uid=update.effective_user.id
 if action=='show':
  rows=get_watch(uid); await update.message.reply_text('⭐ Your watchlist is empty.' if not rows else '⭐ Your watchlist:\n\n'+'\n'.join(f'• {n} ({s}) — {"🟢 monitoring" if e else "⏸️ paused"}'+(f' | Last price: {p}' if p is not None else '') for s,n,e,p in rows)); return True
 sym=symbol_for(company)
 if not sym: await update.message.reply_text(f"I couldn't identify '{company}' as a stock."); return True
 if action=='remove': await update.message.reply_text(f'🗑️ Removed {company} ({sym}) from your watchlist.' if remove_watch(uid,sym) else f'{company} ({sym}) is not in your watchlist.'); return True
 name=company.title()
 try:name=(await asyncio.to_thread(quote,sym)).get('name') or name
 except Exception as e:print(f'Add quote lookup failed: {e!r}')
 add_watch(uid,sym,name); await update.message.reply_text(f'⭐ Added {name} ({sym}) to your watchlist.'); return True

async def handle_message(update,context):
 if not update.message or not update.message.text:return
 msg=update.message.text.strip(); uid=update.effective_user.id
 if context.user_data.get('onboarding_step') is not None:
  step=context.user_data['onboarding_step']; field=ONBOARD[step][0]; val=None if msg.lower() in {'skip','none','no'} else msg; update_prefs(uid,**{field:val}); save_message(uid,'user',msg); step+=1
  if step>=len(ONBOARD):update_prefs(uid,onboarding_completed=1);context.user_data.pop('onboarding_step',None);await update.message.reply_text('✅ Thanks! Your Atlas preferences are saved.\n\nYou can now chat naturally.')
  else:context.user_data['onboarding_step']=step;await update.message.reply_text(ONBOARD[step][1])
  return
 if await handle_watch(update,context):return

 # PDF is the default source after upload, but explicit Atlas/market
 # queries continue to work normally.
 normal_atlas_request = (
  'HDFC TOP 100' in normalize(msg)
  or 'HDFC TOP100' in normalize(msg)
  or 'HDFC LARGE CAP' in normalize(msg)
  or bool(stock_from_message(msg))
  or 'WHAT DO YOU KNOW ABOUT ME' in msg.upper()
  or 'WHO AM I' in msg.upper()
 )

 if not normal_atlas_request:
  if await pdf_answer(update,uid,msg):return

 save_message(uid,'user',msg)
 try:
  mf=None
  if ('HDFC TOP 100' in normalize(msg) or 'HDFC TOP100' in normalize(msg) or 'HDFC LARGE CAP' in normalize(msg)):
   print('Fetching HDFC Top 100 / HDFC Large Cap NAV...'); mf=await asyncio.to_thread(hdfc_nav)
  st=None
  if not mf:
   s=stock_from_message(msg)
   if s:
    print(f'Fetching stock: {s}')
    try:st=await asyncio.to_thread(quote,s)
    except Exception as e:print(f'Stock lookup failed: {e!r}')
  p=prefs(uid); h=history(uid); pt='\n'.join(f'{r.upper()}: {m}' for r,m in h); pref='\n'.join(f'{k}: {v}' for k,v in p.items() if k!='user_id' and v not in (None,'',0))
  if 'WHAT DO YOU KNOW ABOUT ME' in msg.upper() or 'WHO AM I' in msg.upper():
   prompt=f'You are Atlas. Use only saved preferences and conversation history. Preferences:\n{pref}\nHistory:\n{pt}\nAnswer concisely. Do not invent personal information.'
  elif mf:
   prompt=f'''You are Atlas. User question: {msg}\n\nLIVE DATA:\nCurrent scheme name: {mf.get('scheme_name')}\nFormer name: HDFC Top 100 Fund\nScheme code: {mf.get('scheme_code')}\nNAV: {mf.get('nav')}\nNAV date: {mf.get('date')}\nFund house: {mf.get('fund_house') or 'HDFC Asset Management Company Limited'}\nSource: {mf.get('source')}\n\nAnswer ONLY from this data. Never substitute HDFC Bank or another fund. Clearly state that HDFC Top 100 Fund is now HDFC Large Cap Fund.'''
  elif st:
   prompt=f'''You are Atlas. User question: {msg}\nLIVE DATA:\nCompany: {st.get('name')}\nSymbol: {st.get('symbol')}\nExchange: {st.get('exchange')}\nCurrency: {st.get('currency')}\nPrice: {st.get('close')}\nPrevious Close: {st.get('previous_close')}\nChange: {st.get('change')}\nPercent Change: {st.get('percent_change')}\nOpen: {st.get('open')}\nHigh: {st.get('high')}\nLow: {st.get('low')}\nAnswer only from supplied data. Do not invent or guarantee returns.'''
  else:prompt=f'You are Atlas, a professional AI Financial Assistant. Preferences:\n{pref}\nHistory:\n{pt}\nQuestion:\n{msg}\nAnswer clearly and concisely. Do not invent facts. Do not treat ordinary words as tickers. If a requested fund NAV cannot be fetched, say so and never substitute another fund.'
  r=await asyncio.to_thread(groq_client.chat.completions.create,model=MODEL_NAME,messages=[{'role':'system','content':'You are Atlas, a professional AI Financial Assistant.'},{'role':'user','content':prompt}],temperature=.2,max_tokens=1000); ans=r.choices[0].message.content or "I couldn't generate a response."; await update.message.reply_text(ans); save_message(uid,'assistant',ans)
 except Exception as e:print(f'MAIN ERROR: {e!r}');await update.message.reply_text("Sorry, I couldn't process your request right now.")

async def monitor(application):
 print('Watchlist monitor started')
 while True:
  try:
   for item_id,uid,symbol,name,last in all_watch():
    try:
     q=await asyncio.to_thread(quote,symbol); cur=q.get('close')
     if cur in (None,''):continue
     cur=float(cur)
     if last is None or float(last)==0:set_price(item_id,cur);continue
     old=float(last); move=(cur-old)/old*100
     if abs(move)>=5:await application.bot.send_message(chat_id=int(uid),text=f"{'📈' if move>0 else '📉'} Watchlist alert\n\n{name} ({symbol}) moved {abs(move):.2f}% {'up' if move>0 else 'down'}.\n\nCurrent price: {cur}\n\nThis is a market-data alert, not investment advice.")
     set_price(item_id,cur)
    except Exception as e:print(f'Watchlist check failed for {symbol}: {e!r}')
  except Exception as e:print(f'Watchlist monitor error: {e!r}')
  await asyncio.sleep(900)

async def post_init(app):app.bot_data['monitor_task']=asyncio.create_task(monitor(app))
async def post_shutdown(app):
 t=app.bot_data.get('monitor_task')
 if t and not t.done():t.cancel()
async def error_handler(update,context):print(f'Telegram error: {context.error!r}')

def main():
 init_database(); req=HTTPXRequest(connect_timeout=30,read_timeout=60,write_timeout=60,pool_timeout=30); app=Application.builder().token(TELEGRAM_TOKEN).request(req).post_init(post_init).post_shutdown(post_shutdown).build(); app.add_handler(CommandHandler('start',start)); app.add_handler(MessageHandler(filters.Document.PDF,handle_document)); app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,handle_message)); app.add_error_handler(error_handler); print('========================================');print('Atlas AI Financial Bot is running...');print('========================================');print('HDFC Top 100 -> HDFC Large Cap Fund | AMFI/MFAPI code 119018');print('Yahoo Finance NSE + US | Twelve Data fallback | Groq | SQLite | PDF RAG | Watchlist');print('========================================');app.run_polling(drop_pending_updates=True,allowed_updates=Update.ALL_TYPES)

if __name__=='__main__':main()