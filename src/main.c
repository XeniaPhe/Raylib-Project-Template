#include "raylib.h"
#include "main.h"

int main()
{
    InitWindow(SCREEN_WIDTH, SCREEN_HEIGHT, "Hello Raylib");
    SetTargetFPS(60);

    while (!WindowShouldClose())
    {
        BeginDrawing();
        ClearBackground(RAYWHITE);
        
        DrawText("Hello Raylib", 200, 200, 40, DARKGRAY);
        EndDrawing();
    }

    CloseWindow();
    return 0;
}