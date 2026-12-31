const express = require("express");
const { PrismaClient } = require("@prisma/client");

const prisma = new PrismaClient();
const app = express();
app.use(express.json());

app.get("/tasks", async (_req, res) => res.json(await prisma.task.findMany({ orderBy: { id: "asc" } })));
app.post("/tasks", async (req, res) => {
  if (typeof req.body.title !== "string" || !req.body.title.trim()) return res.status(400).json({ error: "title is required" });
  res.status(201).json(await prisma.task.create({ data: { title: req.body.title } }));
});

module.exports = { app, prisma };
