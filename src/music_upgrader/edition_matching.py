"""Bounded catalog matching with retained rejection evidence."""
import re


def track_title(value):
    from .discovery import label
    value=re.sub(r'\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring)\s+[^)\]]+[\)\]]\s*$', '', value or '', flags=re.I)
    value=re.sub(r"[’'ʼ]", '', value)
    value=re.sub(r'(?<=\w)\.(?=\w|$)', '', value)
    return label(value)


def match_editions(automation, source, library, suggested_id=None):
    from .discovery import label
    query=library['artist']+' '+library['title']
    page={'items':[source.tidal_snapshot(suggested_id)],'total':1} if suggested_id else source.search_editions(query)
    items=list(page['items']);total=page.get('total',len(items));pages=1;offset=len(items)
    complete=offset>=total
    while not suggested_id and not complete and pages<10:
        extra=source.search_editions(query,offset=offset);pages+=1
        previous_ids={item['id'] for item in items}
        if extra.get('total',total)!=total or not extra['items'] or any(item['id'] in previous_ids for item in extra['items']):break
        items.extend(extra['items']);offset+=len(extra['items']);complete=offset>=total
    diagnostics={'search_total':total,'search_pages':pages,'search_complete':complete,'candidates':[]}
    from .upgrade_potential import upgrade_potential, plausible_album
    plausible=[item for item in items if plausible_album(library,item)]
    qualities=[upgrade_potential(library.get('files',[]),item.get('catalog_quality')) for item in plausible]
    potential='potential' if 'potential' in qualities else 'unknown' if 'unknown' in qualities or not plausible else 'none'
    diagnostics['upgrade_potential']=potential
    diagnostics['quality_evidence']=[{'id':item['id'],'artist':item['artist'],'title':item['title'],'catalog_quality':item.get('catalog_quality'),'upgrade_potential':quality} for item,quality in zip(plausible,qualities)]
    if complete and potential=='none':
        return {'state':'no_upgrade','reason':'No potential upgrade among plausible Tidal editions.','library':library,'upgrade_potential':'none','matching_diagnostics':diagnostics}
    if complete and potential=='unknown' and plausible:
        return {'state':'needs_review','reason':'Upgrade potential unknown; catalog quality does not establish an improvement over the library.','library':library,'upgrade_potential':'unknown','matching_diagnostics':diagnostics}
    matches=[];seen=set()
    for item in items:
        if item['id'] in seen:continue
        seen.add(item['id'])
        candidate={'id':item['id'],'artist':item['artist'],'title':item['title'],'reasons':[]}
        diagnostics['candidates'].append(candidate);reasons=candidate['reasons']
        if label(item['title'])!=label(library['title']):reasons.append('Album title differs')
        if label(item['artist'])!=label(library['artist']):reasons.append('Artist credit differs')
        if reasons:continue
        if upgrade_potential(library.get('files',[]),item.get('catalog_quality'))=='none':
            reasons.append('No potential upgrade for this edition');continue
        automation._lookup_stage='edition'
        tidal=source.tidal_snapshot(item['id'],refresh=True) if getattr(automation,'_refresh_match',False) else source.tidal_snapshot(item['id'])
        automation._lookup_stage='matching'
        comparison=automation.planning.compare(library,tidal)
        reasons.extend(comparison.get('issues',[]))
        if comparison['requires_review'] and not reasons:reasons.append('Edition evidence requires review')
        for row in comparison['rows']:
            left,right=row['library'] or {},row['tidal'] or {}
            position=f"{row.get('disc','?')}/{row.get('number','?')}"
            if not left or not right:reasons.append('Track missing at '+position);continue
            if track_title(left.get('title'))!=track_title(right.get('title')):reasons.append('Track title differs at '+position)
            if label(left.get('version'))!=label(right.get('version')):reasons.append('Track version differs at '+position)
        if not reasons:matches.append(tidal)
    if not complete:reason='Search incomplete; review remaining Tidal results.'
    elif len(matches)>1:reason='Multiple editions pass matching; choose a Tidal edition.'
    elif not matches:
        relevant=[c for c in diagnostics['candidates'] if 'Album title differs' not in c['reasons'] and 'Artist credit differs' not in c['reasons']]
        reasons=list(dict.fromkeys(r for c in relevant for r in c['reasons']))
        reason='No edition passed matching: '+('; '.join(reasons[:3]) if reasons else 'No matching artist and album labels found.')
    elif upgrade_potential(library.get('files',[]),matches[0].get('catalog_quality'))!='potential':
        reason='Upgrade potential unknown for the matching edition.'
    else:return {'state':'matched','reason':'Artist, album, version and complete track listing match.','library':library,'tidal':matches[0],'upgrade_potential':upgrade_potential(library.get('files',[]),matches[0].get('catalog_quality')),'matching_diagnostics':diagnostics}
    return {'state':'needs_review','reason':reason,'library':library,'matching_diagnostics':diagnostics}
