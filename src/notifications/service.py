import re

from sqlalchemy import text

from src.db.db import engine
from src.embedding.hybrid_search import MIN_RELEVANCE_SCORE, search_hybrid
from src.news_topics import get_main_topic
from src.notifications.sender import send_notification_to_user
from src.notifications.store import save_notification


def clean_notification_body(description, topic):
    body = (description or "").strip()
    body = re.sub(
        r"^\((?:Dân Trí|VnExpress|Tuổi Trẻ|VietNamNet)\)\s*[-–—:]\s*",
        "",
        body,
        flags=re.IGNORECASE,
    )
    return body or f"Tin mới về {topic}."


def get_notification_preferences():
    # Lấy danh sách sở thích của người dùng
    with engine.connect() as connection:
        return connection.execute(text("""
            SELECT p.user_id, p.topic FROM user_preferences p
            JOIN users u ON u.id = p.user_id
            WHERE u.is_active = 1
            ORDER BY p.user_id, p.id
        """)).fetchall()


def find_matching_articles(topic, new_articles, min_score=MIN_RELEVANCE_SCORE):
    if not new_articles:
        return []
    main_topic = get_main_topic(topic)
    if main_topic is not None:
        return [
            article
            for article in new_articles
            if (article.get("main_category") or article.get("category")) == main_topic
        ]

    article_urls = set()

    for article in new_articles:
        article_urls.add(article["url"])

    dates = []

    for article in new_articles:
        date = article["published_at"].date()
        dates.append(date)

    results = search_hybrid(
        topic,
        min(dates),
        max(dates),
        top_k=len(new_articles),
        article_urls=article_urls,
    )
    filtered_results = []

    for article in results:
        if article["hybrid_score"] >= min_score:
            filtered_results.append(article)

    return filtered_results


def notify_new_articles(new_articles):
    if not new_articles:
        return

    user_articles = {}
    for preference in get_notification_preferences():
        matches = find_matching_articles(preference.topic, new_articles)
        selected = user_articles.setdefault(preference.user_id, {})
        for article in matches:
            url = article["url"]
            if url not in selected or get_main_topic(preference.topic) is not None:
                selected[url] = preference.topic

    for user_id, matches in user_articles.items():
        created = sent = 0
        for url, topic in matches.items():
            try:
                # Lưu từng bài trước; lỗi push không làm mất hộp thông báo.
                if not save_notification(user_id, url, topic):
                    continue
                created += 1
                with engine.connect() as connection:
                    article = connection.execute(
                        text("SELECT id, title, description FROM articles WHERE url = :url"),
                        {"url": url},
                    ).mappings().one()
                sent += send_notification_to_user(
                    user_id=user_id,
                    title=article["title"],
                    body=clean_notification_body(article["description"], topic),
                    data={
                        "screen": "notifications",
                        "article_url": url,
                        "topic": topic,
                        "notification_tag": f"newsora_article_{article['id']}",
                    },
                )
            except Exception as exc:
                print(f"Lỗi thông báo cho user {user_id}, bài {url}: {exc}")
        if created:
            print(f"User {user_id}: đã lưu {created} thông báo, gửi {sent} thông báo đẩy theo từng bài.")
