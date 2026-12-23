-- runs once, when the postgres volume is created
CREATE ROLE urbancart LOGIN PASSWORD 'urbancart';
CREATE DATABASE urbancart OWNER urbancart;
