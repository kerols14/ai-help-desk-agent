-- Agent console reports. Each query starts with "-- name: <name>".
-- "Self-solved" means the employee fixed it with a knowledge base article, so no ticket was needed.

-- name: totals
SELECT COUNT(*)                                                     AS conversations,
       SUM(outcome = 'self_solved')                                 AS self_solved,
       SUM(outcome = 'ticket_created')                              AS tickets,
       SUM(outcome = 'open')                                        AS still_open,
       ROUND(100.0 * SUM(outcome = 'self_solved')
             / NULLIF(SUM(outcome IN ('self_solved', 'ticket_created')), 0), 0) AS deflection_pct,
       ROUND(100.0 * AVG(confidence), 0)                            AS avg_confidence,
       SUM(outcome = 'ticket_created' AND priority IN ('Critical', 'High')) AS urgent_tickets,
       SUM(mode = 'claude')                                         AS claude_conversations
FROM agent_conversations;

-- name: by_category
-- How each kind of problem ends: solved by self-help or sent to a technician.
SELECT category,
       COUNT(*)                         AS conversations,
       SUM(outcome = 'self_solved')     AS self_solved,
       SUM(outcome = 'ticket_created')  AS tickets,
       ROUND(100.0 * SUM(outcome = 'self_solved') / COUNT(*), 0) AS self_solved_pct
FROM agent_conversations
WHERE category IS NOT NULL AND outcome <> 'open'
GROUP BY category
ORDER BY conversations DESC, category;

-- name: article_effectiveness
-- Each article the agent suggested, and how often it actually fixed the problem.
SELECT article_slug,
       COUNT(*)                         AS suggested,
       SUM(outcome = 'self_solved')     AS solved,
       ROUND(100.0 * SUM(outcome = 'self_solved') / COUNT(*), 0) AS solve_rate
FROM agent_conversations
WHERE article_slug IS NOT NULL AND outcome <> 'open'
GROUP BY article_slug
ORDER BY suggested DESC, solve_rate DESC;

-- name: priority_mix
SELECT priority, COUNT(*) AS tickets
FROM agent_conversations
WHERE outcome = 'ticket_created'
GROUP BY priority
ORDER BY CASE priority WHEN 'Critical' THEN 1 WHEN 'High' THEN 2 WHEN 'Medium' THEN 3 ELSE 4 END;

-- name: knowledge_gaps
-- Tickets opened without any self-help article being tried: ideas for new articles.
SELECT c.conversation_id, c.first_message, c.category, c.priority, c.ticket_id
FROM agent_conversations c
WHERE c.outcome = 'ticket_created' AND c.article_slug IS NULL
ORDER BY c.started_at DESC
LIMIT 6;

-- name: recent
SELECT c.conversation_id, c.started_at, c.outcome, c.category, c.priority, c.ticket_id, c.mode,
       c.first_message, r.full_name AS requester, r.department,
       (SELECT COUNT(*) FROM agent_messages m WHERE m.conversation_id = c.conversation_id) AS message_count
FROM agent_conversations c
JOIN requesters r ON r.requester_id = c.requester_id
ORDER BY c.started_at DESC, c.conversation_id DESC
LIMIT 10;
