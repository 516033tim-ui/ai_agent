from __future__ import annotations

import random
import sys
import time
from collections import deque

try:
    import pygame
except ImportError:
    print("缺少 pygame，請先執行：uv add pygame")
    sys.exit(1)


WIDTH, HEIGHT = 640, 480
CELL = 20
GRID_W = WIDTH // CELL
GRID_H = HEIGHT // CELL
FPS = 10

BLACK = (0, 0, 0)
WHITE = (240, 240, 240)
GREEN = (0, 200, 0)
DARK_GREEN = (0, 140, 0)
RED = (220, 50, 50)
GRAY = (60, 60, 60)


def random_food(snake: deque[tuple[int, int]]) -> tuple[int, int]:
    while True:
        pos = (random.randrange(GRID_W), random.randrange(GRID_H))
        if pos not in snake:
            return pos


def draw_cell(screen: pygame.Surface, color: tuple[int, int, int], pos: tuple[int, int]) -> None:
    x, y = pos
    rect = pygame.Rect(x * CELL, y * CELL, CELL, CELL)
    pygame.draw.rect(screen, color, rect)
    pygame.draw.rect(screen, GRAY, rect, 1)


def main() -> None:
    pygame.init()
    screen = pygame.display.set_mode((WIDTH, HEIGHT))
    pygame.display.set_caption("貪吃蛇")
    clock = pygame.time.Clock()
    font = pygame.font.SysFont("Microsoft JhengHei", 24)

    snake = deque([(GRID_W // 2, GRID_H // 2), (GRID_W // 2 - 1, GRID_H // 2), (GRID_W // 2 - 2, GRID_H // 2)])
    direction = (1, 0)
    pending_direction = direction
    food = random_food(snake)
    score = 0
    game_over = False

    while True:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pygame.quit()
                return
            if event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    pygame.quit()
                    return
                if game_over and event.key == pygame.K_r:
                    return main()
                if event.key == pygame.K_UP and direction != (0, 1):
                    pending_direction = (0, -1)
                elif event.key == pygame.K_DOWN and direction != (0, -1):
                    pending_direction = (0, 1)
                elif event.key == pygame.K_LEFT and direction != (1, 0):
                    pending_direction = (-1, 0)
                elif event.key == pygame.K_RIGHT and direction != (-1, 0):
                    pending_direction = (1, 0)

        if not game_over:
            direction = pending_direction
            head_x, head_y = snake[0]
            dx, dy = direction
            new_head = (head_x + dx, head_y + dy)

            hit_wall = not (0 <= new_head[0] < GRID_W and 0 <= new_head[1] < GRID_H)
            hit_self = new_head in snake
            if hit_wall or hit_self:
                game_over = True
            else:
                snake.appendleft(new_head)
                if new_head == food:
                    score += 1
                    food = random_food(snake)
                else:
                    snake.pop()

        screen.fill(BLACK)

        for pos in snake:
            draw_cell(screen, DARK_GREEN, pos)
        draw_cell(screen, RED, food)

        score_text = font.render(f"分數: {score}", True, WHITE)
        screen.blit(score_text, (10, 10))

        if game_over:
            over_text = font.render("遊戲結束，按 R 重新開始，ESC 離開", True, WHITE)
            rect = over_text.get_rect(center=(WIDTH // 2, HEIGHT // 2))
            screen.blit(over_text, rect)

        pygame.display.flip()
        clock.tick(FPS)


if __name__ == "__main__":
    main()
