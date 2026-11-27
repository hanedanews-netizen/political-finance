import csv,sqlite3,pathlib,sys,datetime,json,urllib.parse,os
root=pathlib.Path(os.environ.get('FINANCE_ROOT','/archive')); out=pathlib.Path(sys.argv[1] if len(sys.argv)>1 else 'data'); out.mkdir(parents=True,exist_ok=True)
def connect(name): return sqlite3.connect((root/'database'/name).as_uri()+'?mode=ro',uri=True,timeout=30)
def official(url,region):
 try:
  u=urllib.parse.urlsplit(url or ''); h=u.hostname or ''; suffix={'東京都':'metro.tokyo.lg.jp','神奈川県':'pref.kanagawa.jp'}[region]; return u.scheme=='https' and not u.username and not u.password and (h==suffix or h.endswith('.'+suffix))
 except ValueError:return False
with connect('archive_catalog.sqlite3') as db: docs=db.execute("SELECT title,authority,report_year,url,source_page,sha256 FROM finance_documents_v1 WHERE status='done' AND authority IN ('東京都','神奈川県') ORDER BY authority,title,url").fetchall()
with connect('finance_page_count.sqlite3') as db: counts={(s,a):p for s,a,p in db.execute("SELECT sha256,authority,pages FROM page_counts WHERE status='done'")}
rows=[]; rejected=0
for title,a,y,url,source,s in docs:
 if not official(url,a): rejected+=1;continue
 rows.append([title,a,y,counts.get((s,a),''),url,source if official(source,a) else ''])
if rejected: raise SystemExit(f'Unexpected official URL: {rejected} rows; inspect before publishing')
if not rows: raise SystemExit('No rows')
for name,encoding in [('reports.csv','utf-8-sig')]:
 tmp=out/(name+'.tmp')
 with tmp.open('w',encoding=encoding,newline='') as f:
  w=csv.writer(f);w.writerow(['title','authority','year','pages','pdf_url','source_url']);w.writerows(rows)
 tmp.replace(out/name)
meta={'updated_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'total':len(rows),'missing_pages':sum(r[3]=='' for r in rows),'regions':{a:sum(r[1]==a for r in rows) for a in ['東京都','神奈川県']}}
(out/'meta.json.tmp').write_text(json.dumps(meta,ensure_ascii=False),encoding='utf-8');(out/'meta.json.tmp').replace(out/'meta.json');print(meta)
